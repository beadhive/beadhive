# ADR: Trust, validator and release-ordering policies

**Status:** Proposed 2026-12-22, for operator acceptance. Bead `bh-s6la5f`, under `bh-5og32i`
(development-practice policy ADRs from the 2026-12-21 retro).

> This ADR encodes the duties that come with changing the remote validator, the verifier that
> judges its attestations, and the order in which such changes reach installed hosts. It uses the
> shared Policies format defined by
> [Repo test and code invariants as loadable policies](repo-invariants-policies-adr.md) and the id
> prefix `TRU`. It changes no product code. Every test named below was opened and read when this
> was written. The two that guard the validator path set and the verifier were also run against
> a planted mutation, patched in-process by a pytest plugin kept in the scratchpad, with the tree
> untouched (results in the notes).
>
> **Related, and not changed:** [Remote verdict trust](remote-verdict-trust-adr.md) decides what
> a remote verdict counts for; this ADR adds no condition, column or refusal to it. It
> complements these sections of it:
>
> - section 1, the paragraph "Green only" (TRU-9);
> - section 4, the validator path set and digest (TRU-1, TRU-3, TRU-4);
> - section 5, verification at ingest and at use (TRU-2);
> - section 8, the global-only trust configuration and its `validator_digests` (TRU-5);
> - Amendment GP, its subsection "The validator digest changes" (TRU-5, TRU-6);
> - Amendment VP, the verifier over the run's attested path set (TRU-2, TRU-3). VP is
>   **Proposed** in that ADR while its code shipped in v0.54.4; TRU-2 stands or falls with it.
>
> [Config change policies](config-change-policies-adr.md) CFG-7 (set a new key only after every
> reader runs the floor release) is the rule for config keys; TRU-6 does not restate it.

## Context

**The validator and the verifier run in different places.** The validator is the tree that
judges a remote run: the verdict workflow `.github/workflows/validate-dispatch.yml` plus
`VALIDATOR_TOOLING_PATHS` in `src/beadhive/modules/work/domain/validator_digest.py` (the setup
action, the toolchain installer and pins, the main-only git producer `validate-git.yml`, the
runner, the shard plugin, the fence port and profiles, the leg-seed verifier and seed rules, the
verdict and attestation writers and their imports). It runs on GitHub from the default branch's
commit (`github.workflow_sha`), never from the candidate. The verifier,
`src/beadhive/modules/work/application/keyless_verifier.py`, is not in the path set: it runs in
`bh` on the host whose gate reads the attestation, recomputes the validator digest from local git
at the certificate's `buildSignerDigest`, and accepts only a digest on the operator's
`work.validation_trust.<entry>.validator_digests` allow-list. So one release can change what the
validator signs while the verifier that has to accept it is an older release, and a change to the
path set or to any file in it changes the digest that the allow-list must hold.

**Change type.** The shared format scopes a policy by paths and by `add`, `modify`, `delete` or
`any`. The change type this ADR covers, trust/validator, is expressed as paths: the validator path
set above, `src/beadhive/modules/work/domain/validator_digest.py` (which holds
`VALIDATOR_TOOLING_PATHS`), `keyless_verifier.py`, and `.github/workflows/validate-*.yml` (today
`validate-dispatch.yml`, `validate-git.yml` and `validate-seed.yml`; the phase-1
`validate.yml` does not match and stays advisory under section 4 of the trust ADR).

Three incidents and one operator direction motivate the policies.

- **`bh-7sfaiq`, the v0.54.3 bootstrap refusal.** `bh-atzrge` added
  `.github/workflows/validate-git.yml` to `VALIDATOR_TOOLING_PATHS`. On 2026-12-21 the v0.54.3
  release-exact run on GitHub Actions was green, but every remote key was refused with
  `validator-digest-mismatch`: the validator path was absent at `ff3732093` (v0.54.2), the
  run's `workflow_sha`. The verifier recomputed the digest there with the candidate's path-set
  constant, which names a file that commit does not hold. All 9 keys ran locally: the proof read
  took 1518 s and the release 2441 s, against about 15 to 18 min otherwise (all figures from the
  `bh-7sfaiq` description). The fix, `bh-x66bre`, verifies over the path set the run attested; it
  shipped in v0.54.4 (`CHANGELOG.md`, v0.54.4: verify the validator digest over the run's attested
  path set).
- **`bh-00n4zk` moved to v0.54.5.** The seeded rust leg cache changes validator files
  (`validate-dispatch.yml`, `scripts/validate_leg_seed.py`, `scripts/validate_seed.py`). The
  operator's 2026-12-21 decision to land it only after the fixed verifier was installed, and so
  in v0.54.5 rather than v0.54.4, is recorded in the operator memory note
  `release-0544-grant-1221`, not in a bead. `CHANGELOG.md` confirms the result: v0.54.4 carries
  the verifier fix, v0.54.5 the leg-cache features. The bead's own design states the digest
  handoff: compute the digest at the tag and hand the operator an additive allow-list set, which
  the Mac confirms against the tag.
- **`bh-hjx8bo`, a remote red rerun in full.** On 2026-12-21 the finish of `bh-ecvn5w` got a
  genuine red from stateful shard 4 of 6 (a data-read guard teardown error, the INV-1 incident
  of the invariants ADR). The gate then reran the whole stateful key locally, as section 1 of the
  trust ADR requires; after about 6 minutes it was 2% done with memory at 26 of 47 GB, and the
  dispatcher killed it. A rerun could not change the outcome. `bh-cn0m6d` (in progress) lists
  three such reds: `bh-ecvn5w`, `bh-qxzifj` and `bh-0c2k1i`.
- **The release pointer on the factory.** The operator memory note `release-0544-grant-1221`
  records that the factory was adopted onto the release pointer on 2026-12-21 at 23:14 PST, and
  that upgrades from then on are `bh host runtime stage`, `switch` and `confirm`, not
  `uv tool install`. `docs/HOST-RUNTIME.md`, section "Bootstrap a host", step 5, states the same
  rule for every long-running host. `bh-h530od` made `bh`'s own upgrade advice follow it.

## Policies

### TRU-1 Every file the validator runs is in the validator path set

- **level:** MUST
- **statement:** MUST: a module that the verdict writer or the attestation writer imports, and a
  file that the shard runner or the setup action loads, is listed in VALIDATOR_TOOLING_PATHS in
  the same change.
- **scope:** paths `src/beadhive/modules/work/domain/validator_digest.py`,
  `src/beadhive/bootstrap/remote_*.py`, `src/beadhive/modules/work/**/*.py`,
  `scripts/validate_runner.py`, `.github/workflows/validate-*.yml`,
  `.github/actions/validate-setup/**`; changes `add`, `modify`
- **enforcement:** repo-policy test
  `tests/test_validator_digest.py::test_the_path_set_covers_the_verdict_writers_import_closure`;
  backstop `tests/test_validate_setup_git_prebuilt.py`
- **evidence:** `bh-08gx1e`
- **note:** In `bh-08gx1e` the fence proof was written by the candidate checkout's
  `scripts/isolation.py`, so candidate code could claim a fence it did not have; the fix moved
  proof production to the validator and added the fence port and profiles to the set (the
  explicit fence membership test below comes from that bead). The import-closure test came
  earlier, with the original path-set commit `518c932e8`. The test
  walks the `beadhive.*` imports of three roots (`bootstrap.remote_attestation_writer`,
  `bootstrap.remote_validation`, `modules.work.application.validator_digest`) through `src/`,
  adds each package `__init__.py`, and fails for any file not in the set; it also fails when an
  entry names a file that does not exist. With
  `src/beadhive/modules/work/domain/remote_attestation.py` removed from the set in a planted
  copy, it failed. It does **not** catch a new script that the workflow YAML or the setup action
  runs, or a new import of `scripts/validate_runner.py`, because it walks `src/` imports only.
  Only these have explicit membership checks instead:
  `test_the_fence_the_runner_builds_and_proves_is_in_the_path_set` (the fence port, its profiles
  and the shard plugin) and the backstop's assertion that the git producer and the setup
  directory are listed. Any other new validator file rests on review. Both tests are in `tests/`,
  so they run in the stateful key; at check and submit they run only when the gate's profile
  includes that key or the stateful probe selects them, which for these modules means the change
  edits the test module itself (they are in no policy group of `tests/stateful_probe.toml`).

### TRU-2 The verifier digests a run over the path set that run attested

- **level:** MUST
- **statement:** MUST: the keyless verifier recomputes the validator digest at the run's
  workflow commit over the path set the run attested, never over the candidate's own
  VALIDATOR_TOOLING_PATHS, and still refuses an attested path absent at that commit.
- **scope:** paths `src/beadhive/modules/work/application/keyless_verifier.py`,
  `src/beadhive/modules/work/domain/validator_digest.py`,
  `src/beadhive/modules/work/application/validator_digest.py`; changes `modify`, `delete`
- **enforcement:** repo-policy test
  `tests/test_keyless_verifier.py::test_the_v0543_bootstrap_verifies_end_to_end`; backstop
  `tests/test_keyless_verifier.py::test_the_validator_is_verified_over_the_attested_path_set`
- **evidence:** `bh-7sfaiq`
- **note:** The primary test writes an attestation under the old path set, switches the
  constant to the new one, shows that recomputing over the new set at the old commit raises
  (the v0.54.3 refusal), and requires the full verification to accept. The backstop is a
  9-row table: a set that matches the candidate, the v0.54.3 bootstrap, an attested path absent
  at the commit, a shrunk set that is not allow-listed, an unsorted set, a set that omits a file
  under a directory entry, a recomputed digest that is not the attested one, a directory that
  grew, and a set without the verdict workflow. With
  `_attested_validator` patched in a planted copy to digest the candidate's set, the primary test
  and 5 table rows failed. `test_an_attestation_without_a_path_set_is_refused_by_the_schema`
  keeps a document without `validator.paths` refused (`attestation-schema`). That is the legacy
  case, handled as before per Amendment VP: the schema requires `paths`, so such a document is
  refused before the digest check ever runs and the path-set rule in the statement does not
  apply to it; the test and the `bh-x66bre` acceptance row agree. These tests prove
  the code in the tree; they say nothing about which release a host has installed (TRU-3). They
  run in the stateful key, with the same probe caveat as TRU-1. Amendment VP of the trust ADR,
  which states this rule and why a run cannot shrink its set, is Proposed; if the operator
  rejects it, withdraw this policy.

### TRU-3 A validator change that needs a new verifier lands after that verifier is installed

- **level:** MUST
- **statement:** MUST: a change to the validator path set or the verdict workflow that the
  verifier of an installed release would refuse lands in a release only after an earlier release
  carrying a verifier that accepts it is installed on every host whose gates read remote
  attestations.
- **scope:** paths `src/beadhive/modules/work/domain/validator_digest.py`,
  `src/beadhive/modules/work/application/keyless_verifier.py`,
  `.github/workflows/validate-*.yml`, `.github/actions/validate-setup/**`,
  `scripts/install_toolchain.py`, `scripts/toolchain.toml`, `scripts/isolation.py`,
  `scripts/isolation-profiles.toml`, `scripts/validate_runner.py`,
  `scripts/validate_shard_plugin.py`, `scripts/validate_leg_seed.py`,
  `scripts/validate_seed.py`, `src/beadhive/bootstrap/remote_*.py`,
  `src/beadhive/modules/work/**/*.py`; changes `any`
- **enforcement:** review-attestation item
- **evidence:** `bh-7sfaiq`
- **note:** v0.54.3 shipped a path-set change that the verifier could not accept, so a green
  release run counted for nothing. The ordering decision that followed (`bh-00n4zk` held to
  v0.54.5, after the v0.54.4 verifier fix was installed) is in the operator memory note
  `release-0544-grant-1221`. Nothing checks the order: no gate reads which release a host runs
  before a validator change lands. A refused attestation fails closed (the key runs locally), so
  a violation costs wall-clock and host load, not trust. With a v0.54.4 or later verifier
  installed, adding a file to the path set no longer needs a new verifier, so the rule now bites
  only for a change that needs new verifier behaviour. **Unverified:** which copy of `bh`, the
  installed one or the candidate checkout, ran the refusing verifier at the v0.54.3 release proof
  read; `bh-7sfaiq` says only that it applied the candidate's path-set constant. The reviewer
  attests that the bead states whether the installed verifier accepts runs of the new validator,
  and, if not, which release must be installed first.

### TRU-4 A change to a validator path records the digest it rotates to

- **level:** MUST
- **statement:** MUST: a bead that changes a file in the validator path set records in its notes
  the validator digest at its tip and the validator paths it adds or removes, so the reviewer
  sees the trust change.
- **scope:** paths `src/beadhive/modules/work/domain/validator_digest.py`,
  `.github/workflows/validate-dispatch.yml`, `.github/workflows/validate-git.yml`,
  `.github/actions/validate-setup/**`, `scripts/install_toolchain.py`, `scripts/toolchain.toml`,
  `scripts/isolation.py`, `scripts/isolation-profiles.toml`, `scripts/validate_runner.py`,
  `scripts/validate_shard_plugin.py`, `scripts/validate_leg_seed.py`,
  `scripts/validate_seed.py`, `src/beadhive/__init__.py`, `src/beadhive/bootstrap/__init__.py`,
  `src/beadhive/bootstrap/remote_*.py`, `src/beadhive/modules/__init__.py`,
  `src/beadhive/modules/work/__init__.py`, `src/beadhive/modules/work/application/__init__.py`,
  `src/beadhive/modules/work/application/validator_digest.py`,
  `src/beadhive/modules/work/domain/__init__.py`,
  `src/beadhive/modules/work/domain/advisory_verdict.py`,
  `src/beadhive/modules/work/domain/remote_*.py`; changes `any`
- **enforcement:** review-attestation item
- **evidence:** `8c0e73d5b`
- **note:** Commit `8c0e73d5b` (`bh-08gx1e`) added the section "Before the first run: a
  validator change on a bead branch" to
  [the validator-digest allow-list runbook](../runbooks/validator-digest-allow-list.md): the digest
  depends only on the paths and their blob ids, so the tip already names the digest `main` will
  carry, and the bead records it, its tip and the paths added or removed in NOTES. `bh-08gx1e`'s
  NOTES and the submit comment of `bh-00n4zk.3` (VALIDATOR DIGEST CHANGES) follow it. No check
  computes or reports the digest at submit; the reviewer compares the diff with the path set and
  the NOTES with the tip. The globs `src/beadhive/bootstrap/remote_*.py` and
  `src/beadhive/modules/work/domain/remote_*.py` match exactly the path-set files there today;
  `.github/workflows/validate-seed.yml` is not in the set and is left out. The tip digest is for
  review only; the allow-list entry is computed at the release tag (TRU-5).

### TRU-5 Add the new digest at the release tag, additively, through the operator

- **level:** MUST
- **statement:** MUST: after a release that changes the validator digest is pushed, compute the
  digest at the release tag and hand the operator the existing allow-list plus the new digest;
  never compute it from an unpushed tree, and never drop an existing entry in the same step.
- **scope:** paths `src/beadhive/modules/work/domain/validator_digest.py`,
  `.github/workflows/validate-dispatch.yml`, `.github/workflows/validate-git.yml`,
  `.github/actions/validate-setup/**`, `scripts/**`, `src/beadhive/bootstrap/remote_*.py`,
  `src/beadhive/modules/work/**/*.py`; changes `any`
- **enforcement:** reminder
- **evidence:** `bh-00n4zk`
- **note:** The rule is in Amendment GP of the trust ADR ("The validator digest changes": at the
  release tag, after the push, additive, the old digest kept while older runs are verified) and
  in the design of `bh-00n4zk` (the Mac confirms against the tag). The two runs of it are
  recorded only in operator memory notes, not beads: v0.54.3 (`release-0543-grant-1220`: digest
  `44b9392b...` handed over as the 8 existing digests plus it, listed add-only on the Mac,
  8 to 9) and v0.54.5 (`release-0544-grant-1221`: digest `656b1418...`, 9 to 10, authority
  revision 142). `validator_digests` is global-only fleet config (trust ADR section 8), and
  publishing fleet config is the operator's (CFG-9); the `bh-00n4zk` design has the Mac confirm
  the set against the tag, and both memory notes record the Mac listing it. Nothing checks the
  step. Until the
  digest is listed, accept mode refuses (`validator-digest-unknown`) and every remote key runs
  locally, which is fail-closed but slow. Nothing checks additivity either: `bh config set`
  replaces the list whole (runbook step 5), and a digest that is left out stops counting at its
  next use (runbook, "Removing a digest"). The scope is wide (`scripts/**`) because the trigger
  is a release that carries any validator change; a change outside the set triggers nothing.

### TRU-6 A change an installed release reads or verifies carries a rollout-ordering section

- **level:** MUST
- **statement:** MUST: the plan of a change that an installed or older release reads or verifies
  carries a rollout-ordering section naming the release that ships the reader or verifier, the
  release that ships the writer, what is installed, allow-listed or published between them, and
  the rollback.
- **scope:** paths `.github/workflows/validate-*.yml`, `.github/actions/validate-setup/**`,
  `src/beadhive/modules/work/**/*.py`, `src/beadhive/bootstrap/remote_*.py`,
  `src/beadhive/schemas/**`, `src/beadhive/modules/config/contracts.py`, `docs/design/**`;
  changes `any`
- **enforcement:** review-attestation item
- **evidence:** `bh-7sfaiq`
- **note:** Examples of what an installed release reads or verifies: a validator file, the
  verifier, an attestation or verdict schema, a trust config field, and a workflow that the
  client dispatches. The plan behind `bh-atzrge` (Amendment GP) has a subsection on the digest
  change that names the allow-list step but not how the verifier recomputes the digest for the
  release that adds a file; `bh-7sfaiq` followed. The design of `bh-00n4zk` is the model: an
  order of beads, the digest computed at the tag and handed over additively, `seed_identity`
  published only after every reader runs a release that knows the key, and a one-step rollback
  (LC.5). For config keys the specific rule is CFG-7. No check reads a plan for this section (a
  search of `src/beadhive` and `docs/design` for rollout ordering found none); the plan reviewer
  attests it at kickoff, and the change reviewer bounces a change in scope whose plan lacks it.

### TRU-7 bh's upgrade advice on an adopted host names the release pointer

- **level:** MUST
- **statement:** MUST: on a host whose bh runs from the release pointer, the upgrade advice that
  bh prints names bh host runtime stage, switch and confirm, and never a uv tool command.
- **scope:** paths `src/beadhive/install_plane.py`, `src/beadhive/doctor.py`,
  `src/beadhive/mcp.py`, `src/beadhive/observaloop.py`, `src/beadhive/path_duplicates.py`;
  changes `add`, `modify`
- **enforcement:** repo-policy test
  `tests/test_install_plane.py::test_release_pointer_advice_names_the_rollback_and_never_uv`;
  backstop `tests/test_doctor.py`
- **evidence:** `bh-h530od`
- **note:** Before `bh-h530od`, `install_plane` knew no release-pointer plane, so an adopted host
  was told `uv tool upgrade beadhive`, which upgrades a uv environment nothing runs. The primary
  test fails if the release-pointer advice lacks stage, switch, confirm or rollback, or contains
  `uv tool`; sibling tests pin the exact steps, the frame path through the launcher with
  `--rollout`, and detection of an adopted host before the nix plane. In the backstop,
  `test_section_install_on_an_adopted_host_says_stage_switch_confirm`,
  `test_section_install_on_an_adopted_frame_names_the_rollout_path` and
  `test_render_mcp_on_the_release_pointer_gives_its_repair` assert that doctor's output carries
  no `uv tool`, and `tests/test_observaloop.py` asserts the same of its hint on an adopted host
  (the `uv tool install` assertion in `tests/test_mcp.py` is for the container plane). Not
  caught: a site that writes its own command instead of calling
  `install_plane`. Open bead `bh-ttq2jr` names two left over: `src/beadhive/path_duplicates.py`
  (about line 189) treats the uv-wheel `bh` as the expected one, and
  `crates/beadhive/src/wheel.rs` (about line 211) suggests `uv tool install --reinstall`; the
  Rust file is outside this scope because a `crates/` edit needs an operator grant. That bead
  treats the extras install hints (for example `hq_release_catalog_sigstore.py`) as not upgrade
  advice. The tests run in the stateful key, with the same probe caveat as TRU-1.

### TRU-8 Upgrade an adopted host with stage, switch and confirm

- **level:** MUST
- **statement:** MUST: upgrade bh on a host adopted onto the release pointer with bh host runtime
  stage, switch and confirm, or on a frame with the launcher switch in a declared rollout, never
  with uv tool install or a front-door reinstall.
- **scope:** paths `docs/HOST-RUNTIME.md`, `docs/runbooks/**`, `docs/UPGRADING.md`; changes
  `any`
- **enforcement:** reminder
- **evidence:** `none`
- **note:** Sources: `docs/HOST-RUNTIME.md`, section "Bootstrap a host", step 5 (not
  `uv tool install`, not a reinstall of a front door, no sudo after adopt), section 8.3 of
  [the adopt runbook](../runbooks/adopt-release-pointer.md) for a frame, and the operator memory
  note `release-0544-grant-1221` (factory adopted 2026-12-21 23:14 PST). No bead records a
  `uv tool install` on an adopted host; v0.54.4 and v0.54.5 were installed on the factory with
  `uv tool install` before it was adopted, which was the path then (same memory note). Nothing
  blocks the command: it writes a uv environment the launcher does not run, so the daemon stays
  on the old release. TRU-7 only makes the printed advice right. The adopt runbook, "What
  remains unproven", says the Frame Bridge keeps using the uv tool environment; how the Frame
  Bridge is upgraded on an adopted host is **unverified** here and this rule does not cover it.

### TRU-9 A remote red is a real failure

- **level:** MUST
- **statement:** MUST: treat a red remote verdict as a real failure: read the remote run, fix the
  cause and resubmit; never re-dispatch the remote run, or rerun the key by hand, in the hope of
  a green.
- **scope:** paths `**`; changes `any`
- **enforcement:** reminder
- **evidence:** `bh-hjx8bo`
- **note:** This governs what a developer, dispatcher or operator does with a red, not what the
  gate does. Section 1 of the trust ADR ("Green only") is unchanged: a remote red never blocks,
  and the gate runs the key locally so that a host-coupled false red on the runner (`bh-q442v`
  E5) cannot refuse a tree that is green on the factory. That local run is the trust ADR's
  design, not a rerun this rule forbids. A red that turns out host-coupled is still a defect to
  file, not a reason to dispatch again. The proposed mechanism for not paying the full local
  rerun is `on_remote_red` (`bh-hjx8bo`, molecule `bh-cn0m6d`, its trust ADR amendment in bead
  `bh-s0nx4u`), default `local`, which is today's behaviour; until the operator accepts it and
  sets it, nothing blocks a rerun. Whether anything refuses a second dispatch of the same tree
  was not checked here.

## Decision

Adopt TRU-1 to TRU-9 as policies in the shared format. The three deterministic policies are
candidates for the registry's repo-policy key; the six judgment policies are
review-attestation items or reminders. No policy adds or relaxes a condition of the remote
verdict trust ADR. TRU-2 encodes Amendment VP and is withdrawn if the operator rejects it.

## Counts

| Class | Enforcement | Policies | Count |
|---|---|---|---|
| Deterministic | repo-policy test | TRU-1, TRU-2, TRU-7 | 3 |
| Judgment | review-attestation item | TRU-3, TRU-4, TRU-6 | 3 |
| Judgment | reminder | TRU-5, TRU-8, TRU-9 | 3 |
| **Total** | | | **9** |

Deterministic: 3. Judgment: 6 (3 review-attestation items, 3 reminders). MUST: 9. SHOULD: 0.
Level is independent of enforcement: TRU-5, TRU-8 and TRU-9 are MUST with only a reminder
behind them.

## Consequences

- A loader reads nine entries and passes each statement to `actual adr new --policy`.
- The deterministic checks are late: TRU-1, TRU-2 and TRU-7 run in the stateful key, and the
  stateful probe at check and submit selects them only when the change edits their test modules.
  A probe policy group that maps the validator path set and `keyless_verifier.py` to
  `tests/test_validator_digest.py` and `tests/test_keyless_verifier.py` would move them to check
  and submit; that is an amendment, not part of this ADR.
- The release-ordering rules (TRU-3, TRU-5, TRU-6) stay judgment until something reads which
  release each verifying host runs. Candidates: a release preflight that reports a validator
  digest change between the last tag and the release tree, and prints the additive allow-list
  set to hand over.
- TRU-8 and TRU-9 stay reminders until a guard exists: a refusal of `uv tool install` on an
  adopted host, and the accepted `on_remote_red` setting.
