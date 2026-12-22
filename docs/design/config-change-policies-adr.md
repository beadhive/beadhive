# ADR: Config change policies for a new or widened config key

**Status:** Proposed 2026-12-22, for operator acceptance. Bead `bh-uq32l4`, under `bh-5og32i`
(development-practice policy ADRs from the 2026-12-21 retro).

> This ADR encodes the duties that come with adding a config key or widening what an existing
> key accepts, in the shared Policies format defined by
> [Repo test and code invariants as loadable policies](repo-invariants-policies-adr.md). It
> uses the id prefix `CFG`. It changes no product code. Every test, script and recipe named
> below was opened and read when this was written, including what each one does not catch.
>
> **Related:** [Config schema versioning](config-schema-versioning.md) and
> [Configuration ownership and composition](configuration-ownership-and-composition-adr.md) are
> not changed. INV-3 of the invariants ADR (generated evidence stays current) applies to the
> config evidence files and is not restated here.

## Context

Every config section forbids unknown keys: `_Section` in
`src/beadhive/modules/config/contracts.py` sets `extra="forbid"` for each nested section, and
`ConflictConfig` (`work.conflict`) is one of them. A reader on a release older than the one that
introduced a key therefore rejects the whole document that carries it, not just the key. The
guard module `src/beadhive/fleet_reader_guard.py` records the first release that reads each new
key (`KEY_MIN_READER`) and each widened value (`VALUE_MIN_READER`) and refuses a fleet publish
while a reader is older. Two incidents show the duties around it.

- **`bh-qxzifj.4`.** Bead `bh-k4g7z0` added the `work.gate.stateful_probe` keys (`enabled`,
  `manifest`, `phases`) with no `KEY_MIN_READER` entry. The finish of `bh-qxzifj` then went red
  on the remote stateful shard, because
  `tests/test_fleet_reader_guard.py::test_every_widened_value_and_new_key_has_a_floor` found no
  floor for them. The bead records the GHA run and the fix: a floor of `0.54.5` (pyproject was
  `0.54.4`) in commit `c2b22958a`, plus adding `tests/test_fleet_reader_guard.py` to the
  `repo-policy` group of `tests/stateful_probe.toml` so a missing floor shows at check and
  submit instead of at finish.
- **`bh-vlre2x` review finding 3.** The independent review of the generated-artifacts commit
  policy proposed a new `work.conflict` key (an append-only glob list resolved like
  `union_globs`). Finding 3 said: `ConflictConfig` is `extra="forbid"`, so older readers reject
  the key; it needs a `KEY_MIN_READER` entry; it should be per-hive only (`union_globs` resolves
  the per-hive value before the global one in `src/beadhive/config_work_settings.py`); and it
  is set only after every reader upgrades. The review text is a comment on bead `bh-vzvy5c`
  and is summarized in the description of `bh-vlre2x`. No code had shipped when it was
  written; it is a design-review finding, not a production incident.

Three more rules come from operator memory notes, which are not in the repo and have no bead:
`new-fleet-key-breaks-stale-trees`, `fleet-set-needs-sql-route` and
`validate-config-before-handing-out`. Each policy below that rests on one says so. The original
rollout incident behind the guard is bead `bh-3n5p1h` (launchd agents on 0.42.5 rejected
`work.state_push`; stated in the guard module docstring).

## Policies

### CFG-1 A new fleet config key gets a KEY_MIN_READER floor

- **level:** MUST
- **statement:** MUST: a config key that no earlier release read gets a KEY_MIN_READER entry in
  the fleet reader guard, naming the first release that carries it.
- **scope:** paths `src/beadhive/fleet_reader_guard.py`, `src/beadhive/modules/config/contracts.py`,
  `src/beadhive/config_work_settings.py`; changes `add`, `modify`
- **enforcement:** repo-policy test
  `tests/test_fleet_reader_guard.py::test_every_widened_value_and_new_key_has_a_floor`;
  backstop `tests/stateful_probe.toml`
- **evidence:** `bh-qxzifj.4`
- **note:** CFG-1 shares this test with CFG-2 (one test, two rules). The test folds the checked
  config schema
  (`src/beadhive/schemas/contracts/v2.0.0/artifacts/config-v1.schema.json`, a hard-coded path)
  and a pinned v0.44.4 schema copy (`tests/fixtures/config-schema-v0.44.4.json`), and fails
  for any key absent from the old copy that has no floor (a floored ancestor prefix counts, by
  longest-prefix match). It does not catch: a key whose path is host-partitioned (skipped on
  purpose); a floor whose release number is wrong (see CFG-3); a key that lives only inside a
  free-form map or under `additionalProperties`, because the fold follows `properties` (and
  `managed_repos` items) and nothing else, so such keys are invisible to it. The backstop is
  the `repo-policy` group of the stateful probe, which lists the test so `bh work check` and
  submit run it when a change touches `src/*` or `tests/*`;
  before `bh-qxzifj.4` it ran only in the stateful lane
  at finish.

### CFG-2 A widened value of an existing key gets a VALUE_MIN_READER floor

- **level:** MUST
- **statement:** MUST: a release that widens an enum, const or null of an existing config key
  records the first release that reads each widened value in VALUE_MIN_READER.
- **scope:** paths `src/beadhive/fleet_reader_guard.py`, `src/beadhive/modules/config/contracts.py`;
  changes `add`, `modify`
- **enforcement:** repo-policy test
  `tests/test_fleet_reader_guard.py::test_every_widened_value_and_new_key_has_a_floor`
- **evidence:** `bh-q2tud6` (a review finding, not a production incident)
- **note:** The same test covers both rules: it also fails when an existing key accepts an enum
  member, a null, or an unconstrained value that the pinned v0.44.4 copy did not, and no
  `VALUE_MIN_READER` entry exists, where the unconstrained case means the key lost its
  const or enum constraint. The only entries today are `hq.admission_policy: open` and
  null, both `0.45.0` (`docs/CONFIGURATION.md`, section Value floors). The test compares
  against v0.44.4 only, and only three things: const or enum members, a lost const or enum
  constraint, and a newly added `null` type. It does not catch widening to another non-null
  type (a string key that now also accepts an integer, or a new `anyOf` branch), a widened
  numeric range or string pattern, or a widened value inside a free-form map or under
  `additionalProperties` (the fold follows `properties` only). Those are left to review.

### CFG-3 The floor names the first release that actually carries the key

- **level:** MUST
- **statement:** MUST: the release in a KEY_MIN_READER or VALUE_MIN_READER entry is the first
  release whose reader accepts the key or value, which is the release that will ship the
  change, not the release already installed.
- **scope:** paths `src/beadhive/fleet_reader_guard.py`; changes `add`, `modify`
- **enforcement:** review-attestation item
- **evidence:** `bh-qxzifj.4`
- **note:** In `bh-qxzifj.4` the fix named `0.54.5` while pyproject was `0.54.4`: the floor is
  the next release. No test checks the number: CFG-1 only checks that some floor exists, so a
  floor set too low lets a stale reader through and one set too high refuses a reader that
  could read the key. The reviewer attests that the floor equals the release that first carries
  the change (the `Keys of the <release> cycle` comment above the entry names it).

### CFG-4 Regenerate the config schema and its evidence with their scripts

- **level:** MUST
- **statement:** MUST: a change to the config contracts regenerates the checked config schema
  and the release evidence with their generator scripts in the same change; never edit them
  by hand.
- **scope:** paths `src/beadhive/modules/config/contracts.py`,
  `src/beadhive/schemas/contracts/**`, `scripts/generate_config_schema.py`,
  `scripts/generate_contract_release.py`, `scripts/generate_contract_release_evidence.py`;
  changes `add`, `modify`
- **enforcement:** repo-policy test
  `tests/unit/modules/config/test_schema_artifacts.py::test_schema_generation_is_deterministic_and_matches_checked_artifact`;
  backstop `justfile`
- **evidence:** `bh-2kodj`
- **note:** The named test covers the schema artifact only: it fails when the checked
  `config-v1.schema.json` differs from the bytes the generator renders for the current
  contracts. The evidence half (the contract release and its compatibility report) rests on
  the backstop, not on that test. The backstop is the
  `architecture-structural-check` recipe, which runs `scripts/generate_contract_release.py
  --check` and `scripts/generate_contract_release_evidence.py --check`
  (`tests/test_contract_release.py::test_checked_release_is_current_and_install_lookup_is_path_safe`
  and `tests/test_contract_release_evidence.py::test_compatibility_report_is_canonical_and_current`
  test the same currency). Repair with `scripts/generate_config_schema.py` (writes the whole
  current bundle). `bh-2kodj` is the general stale-generated-evidence incident that INV-3
  cites, not a config-key incident; no bead records a config key shipped with a stale schema.
  The config dependency ledger and structural metrics are INV-3's concern.

### CFG-5 Classify every new config key as fleet or host

- **level:** MUST
- **statement:** MUST: a new config key is classified as fleet or host in the configuration
  ownership policy before it ships; a key outside every existing prefix cannot land
  unclassified, and one under a broad fleet prefix is classified by that prefix unless a
  longer host prefix says otherwise (see CFG-11).
- **scope:** paths `src/beadhive/modules/config/application/partition.py`,
  `src/beadhive/modules/config/contracts.py`; changes `add`, `modify`
- **enforcement:** repo-policy test
  `tests/test_config_partition.py::test_every_current_schema_leaf_is_classified`
- **evidence:** `none`
- **note:** `partition_of` matches by longest prefix, and a leaf under no prefix at all
  returns None; the test fails for exactly those leaves, so a new top-level or otherwise
  unprefixed key cannot land without a deliberate fleet or host call. It does not force a call
  for a key under a broad prefix: `FLEET_PREFIXES` holds `work`, `worktrees`, `release`,
  `claude` and `host`, so a new `work.*` key is classified fleet automatically unless a longer
  `HOST_PREFIXES` entry matches it. A host-local key under one of those prefixes lands as
  fleet unless someone adds the host prefix; CFG-11 covers that. Overlap is not caught by
  `test_every_current_schema_leaf_is_classified_exactly_one_side` (it only asserts the
  result is fleet or host, and `partition_of` always resolves a tie to one side). It is caught
  only by `test_host_and_fleet_prefixes_never_overlap` and the import-time `assert` in
  `partition.py`. `test_fleet_keys_and_host_keys_exactly_partition_the_schema_leaves` does not
  catch it: `FLEET_KEYS` and `HOST_KEYS` are both built by filtering the schema leaves through
  `partition_of`, so they are disjoint by construction and that test fails only on unclassified
  leaves. A host key is not read
  from the fleet document, so CFG-1 skips it. No bead records an incident of this rule; the
  test docstring states its purpose.

### CFG-6 Decide per-hive or global scope for a fleet key before it ships

- **level:** MUST
- **statement:** MUST: a new fleet key states whether a hive may override it or only the global
  layer may set it, and the resolver and the validator both implement that decision.
- **scope:** paths `src/beadhive/config_work_settings.py`,
  `src/beadhive/config_consumer_ports.py`, `src/beadhive/config_validate.py`,
  `src/beadhive/modules/config/contracts.py`; changes `add`, `modify`
- **enforcement:** review-attestation item
- **evidence:** `bh-vlre2x`
- **note:** Finding 3 of the `bh-vlre2x` review asked for a per-hive-only key. The code shows
  both shapes. A per-hive-over-global key is resolved in `config_work_settings.py` (for example
  `union_globs`: the hive value, then the global one, then a default), and a global-only key
  is refused when set in a hive layer: `validation_routing_problems` in `config_validate.py`
  does that for `work.validation_trust`, tested by
  `tests/test_validation_routing_config.py::test_trust_set_in_a_hive_layer_is_refused_loudly`.
  No generic test forces the decision for an arbitrary key (only CFG-5 forces fleet versus
  host), so the reviewer attests that the choice is stated, that the resolver matches, and
  that a global-only key has a refusal like the trust one. `config_consumer_ports.py` is the
  adapter that hands narrow settings to consumers, so a resolver that is not routed through it
  is a review finding. That routing is a reviewer practice, not an established rule stated in
  a source.

### CFG-7 Set a new key only after every reader runs the floor release

- **level:** MUST
- **statement:** MUST: a new or widened config key is written into the fleet document only
  after every process and frame that reads it runs the floor release or newer, and never while
  a frame release switch is pending or held.
- **scope:** paths `src/beadhive/fleet_reader_guard.py`, `docs/CONFIGURATION.md`,
  `docs/design/frame-release-upgrade-runbook.md`; changes `any`
- **enforcement:** review-attestation item
- **evidence:** `bh-3n5p1h`
- **note:** Rollout timing is a judgment: the operator or the dispatcher decides when readers
  have upgraded. A runtime preflight helps but is not a gate. `bh config set --scope fleet`
  calls `fleet_reader_guard.preflight`, which refuses while a reader is below the floor or a
  switch is unconfirmed (default mode `refuse`; the unit tests are in
  `tests/test_fleet_reader_guard.py`). It does not catch: a reader whose version is unknown
  (never a refusal); `BH_FLEET_READER_GUARD=warn` or `off`; a fleet writer that bypasses
  the guard (any new fleet writer that does not call it; the section "Fleet config writers" in
  `docs/HOST-RUNTIME.md`, bh-q2tud6, is the audit of today's writers, which are guarded or
  write no fleet keys); readers it does not enumerate
  (it reads this host's live processes and installed units and each frame's attested release,
  not checkouts, see CFG-8); and another frame's switch (`rollout_switches` returns an empty
  list until a Python reader lands). The review of `bh-vlre2x` stated the same rule for its
  own key: the operator sets the hive key after a release carrying the floor is installed on
  every reader.

### CFG-8 Refresh in-flight trees before publishing a new key

- **level:** MUST
- **statement:** MUST: before a new fleet key is published, refresh every in-flight worktree or
  branch to a tree that reads it, or hold the publish until they land.
- **scope:** paths `docs/CONFIGURATION.md`, `docs/runbooks/**`; changes `any`
- **enforcement:** reminder
- **evidence:** `none`
- **note:** Source is the operator memory note `new-fleet-key-breaks-stale-trees` (a new fleet
  key breaks stale branches; the note's stated cause is that `config.load` is not hermetic, and
  its stated remedy is to refresh in-flight trees first). No bead is cited by the note, so
  none is cited here. The guard in CFG-7 enumerates processes, units and frame releases, not
  checkouts, so a
  stale branch is invisible to it; nothing mechanical blocks the publish. For an epic
  container the refresh is `bh work assign` or `claim`, never a hand merge of `main` (operator
  memory note `container-refresh-via-assign`); how a leaf branch is refreshed was not verified
  here. This is a reminder
  with level MUST: nobody blocks a violation yet, so moving it to a check is an amendment.

### CFG-9 The operator publishes fleet config with the SQL route, then rebinds

- **level:** MUST
- **statement:** MUST: the operator publishes a fleet config change with BH_HQ_ROUTE=sql set on
  the bh config set command, and an agent does not publish fleet config.
- **scope:** paths `docs/runbooks/**`, `docs/CONFIGURATION.md`; changes `any`
- **enforcement:** reminder
- **evidence:** `none`
- **note:** Sources are the operator memory notes `fleet-set-needs-sql-route` (the `api` route
  no-ops a fleet set, so prefix the command with `BH_HQ_ROUTE=sql`, then rebind) and
  `fleet-json-no-prod-publication` (publication is operator-only). The repo carries the command
  form once, in `docs/runbooks/validate-seed.md` step 4 (`BH_HQ_ROUTE=sql bh config set --scope
  fleet ...`, followed by `bh config validate`). The rebind step is **unverified**: that
  runbook does not state it, and the only rebind command found in the docs,
  `bh hq authority rebind`, is an HQ authority operation that this ADR did not tie to a fleet
  set. What is rebound, and whether the step is needed, is recorded only as the operator note
  states it, and the statement above therefore omits it. That the `api` route no-ops a fleet
  set is likewise the note's claim; the `config_set` and `_set_in` code was read and shows no
  route check, so the no-op was not reproduced here. Nothing blocks a set on the `api` route.

### CFG-10 Validate the config against the gate-time checks before handing it out

- **level:** MUST
- **statement:** MUST: run bh config validate on the effective config that includes the new
  key, before the config is published or handed to another host.
- **scope:** paths `src/beadhive/config_validate.py`, `docs/runbooks/**`; changes `any`
- **enforcement:** reminder
- **evidence:** `none`
- **note:** Source is the operator memory note `validate-config-before-handing-out` (a shards
  config copy broke every bh gate on 2026-12-15; no bead is cited). `bh config validate` runs
  the schema check plus `validation_routing_problems` and `validation_routing_shard_problems`,
  which are the checks the router and the trust seam repeat at use, so it runs the same
  routing and shard checks the gate repeats; passing it does not prove the gate accepts the
  config. `bh config set` was read: `config_set` runs the fleet reader preflight, then
  `_set_in`, which calls `config_edit.validate` on the single value (types and a few literal
  rules), a plugin-write check, the host runtime freeze, and saves. It does not call
  `validation_routing_problems` or `validation_routing_shard_problems`; those are called only
  from the `bh config validate` command (`cli.py`). That is the file-write path; the SQL and
  `api` routes were not read here. The runbook above runs `bh config validate` after the set,
  not before. A before-publish check therefore stays a human step.

### CFG-11 A host-local key under a broad fleet prefix needs a host prefix

- **level:** MUST
- **statement:** MUST: a new key that is host-local but sits under a fleet prefix (`work`,
  `worktrees`, `release`, `claude` or `host`) gets a longer `HOST_PREFIXES` entry in the same
  change, or the reviewer attests that fleet ownership is intended.
- **scope:** paths `src/beadhive/modules/config/application/partition.py`,
  `src/beadhive/modules/config/contracts.py`; changes `add`, `modify`
- **enforcement:** review-attestation item
- **evidence:** `none`
- **note:** No test forces this call (see CFG-5): `partition_of` classifies the key fleet by
  the broad prefix and every partition test passes. Existing host entries under those
  prefixes (for example `work.identity`, `release.lane`, `worktrees.max_live`) show the
  pattern; the schema-wide partition tests would have passed without them. No bead records
  an incident of this rule.

## Decision

Adopt CFG-1 to CFG-11 as policies in the shared format. The four deterministic policies are
candidates for the registry's repo-policy key; the seven judgment policies are
review-attestation items or reminders. CFG-1 and CFG-2 share one test, and that test
compares only against the pinned v0.44.4 schema.

## Counts

| Class | Enforcement | Policies | Count |
|---|---|---|---|
| Deterministic | repo-policy test | CFG-1, CFG-2, CFG-4, CFG-5 | 4 |
| Judgment | review-attestation item | CFG-3, CFG-6, CFG-7, CFG-11 | 4 |
| Judgment | reminder | CFG-8, CFG-9, CFG-10 | 3 |
| **Total** | | | **11** |

Deterministic: 4. Judgment: 7 (4 review-attestation items, 3 reminders). MUST: 11. SHOULD: 0.

## Consequences

- A loader reads eleven entries and passes each statement to `actual adr new --policy`.
- CFG-8 to CFG-10 stay reminders until something blocks them. Candidates: a preflight that also
  lists in-flight bead branches below the floor, and a `bh config set` option that runs the
  full `bh config validate` before it writes.
- The floor test is the only automatic defence against a missing floor, and it keys on schema
  diffs. A key added without a schema change (a plugin key, a value inside a free-form map)
  is not seen by it, nor is a key inside a free-form map or under `additionalProperties`.
