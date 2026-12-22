# ADR: Integration drift policies: refresh, hotspot overlap and file deletion

**Status:** Proposed 2026-12-22, for operator acceptance. Bead `bh-4c60i8`, under `bh-5og32i`
(development-practice policy ADRs from the 2026-12-21 retro).

> This ADR encodes the duties that keep an open molecule container close to the integration
> branch while main moves, in the shared Policies format defined by
> [Repo test and code invariants as loadable policies](repo-invariants-policies-adr.md). It uses
> the id prefix `INT`. It changes no product code. Every test, guard and function named below
> was opened and read when this was written, including what each one does not catch.
>
> **Related, and not changed:** [Generated artifacts: commit policy](
> generated-artifacts-commit-policy-adr.md) decides which generated files stay committed and how
> a refresh regenerates them. Its Amendment 1 (A1.8 deletion transition, A1.12 finish when main
> moves) is on the in-flight container `wt/bead/epic/bh-vlre2x`, not on `main`, when this was
> written; INT-6 complements it and does not restate its decisions. INV-3 and INV-4 of the
> invariants ADR cover whether generated files are current and made by their script.
> [Config change policies](config-change-policies-adr.md) and
> [Trust, validator and release-ordering policies](
> trust-validator-release-ordering-policies-adr.md) are siblings and are not restated.
>
> **Pending operator decision.** Whether to hold molecule finishes to control release scope, or
> to cut releases at a chosen commit, is undecided. The decision bead is `bh-7ik4ca`, under the
> integration-tail ops epic `bh-5vhxhe`. INT-5 is therefore a SHOULD and is marked pending; this
> ADR does not pre-empt the verdict.

## Context

A molecule lands as one container branch `wt/bead/epic/<epic>`, forked from the integration
branch when its first child is dispatched. While the container is open, main keeps moving. Three
things then go wrong, and the retro of 2026-12-21 counted the cost: operator bead `bh-5vhxhe`
records 12 of 30 beads as integration repairs, 8 of them reconciles after main moved.

**What the repo does today when main moves (read in the tree at `a880ab53e`).**

- A container is refreshed from its integration base only by the lifecycle: `assign` and `claim`
  of a child (`ensure_container` in `src/beadhive/work_logic.py`, reached from
  `src/beadhive/work.py` and `src/beadhive/work_group.py`), and the explicit
  `bh work refresh <epic>` verb (`refresh_epic_container`). All three call
  `worktree.refresh_container` in `src/beadhive/worktree.py`, which merges with the canonical
  subject `chore(merge): refresh <branch> from <upstream>`. On a conflict, a dirty seat or a
  branch that no seat has checked out, it stops without changing the container. `assign` and `claim`
  then warn and provision the child from the stale base; `bh work refresh` exits non-zero. A
  conflicting merge is aborted and the seat left clean, with the conflicted paths listed.
- Nothing refreshes a container that no child is dispatched into. `bh work finish` does not
  refresh: `src/beadhive/work_merge.py` only runs the refresh guard and then merges the container
  onto the base, and a conflicting land is aborted with `bounce_conflict`, nothing landed.
- The lifecycle checks the shape of a refresh, not whether one happened.
  `guard_container_refresh` in `src/beadhive/work_logic.py` runs at child dispatch, single and
  batch merge, and molecule finish; `epic_history_policy` audits the whole spine at submit and
  finish. Both look at subject and parent order (see INT-2).
- The one detector of a moved main asked for, a merge-tree probe of every active container after
  each landing, is bead `bh-bqx9k2` under `bh-5vhxhe`. It was in progress and unmerged when this
  was written: a search of `src/`, `tests/`, `scripts/` and the `justfile` for the bead id finds
  nothing. This ADR does not treat it as existing. The stateful probe of `bh-k4g7z0`
  (`work.gate.stateful_probe`, `src/beadhive/modules/work/application/stateful_probe.py`) is a
  different thing: it selects stateful tests at check and submit and has no part in refresh.

**Incidents.**

- **The 8 reconciles of 2026-12-21.** The count is recorded in the retro text of `bh-n2i3i5`
  and `bh-5vhxhe` and nowhere else; neither lists the 8 beads, and no bead records which they
  are. A search for reconcile beads finds `bh-00n4zk.3`, `bh-jur4jg.3` and `bh-rcpr76.4`
  created on 2026-12-21 and more created on 2026-12-22 (`bh-qxzifj.3`, `bh-qxzifj.5`,
  `bh-00n4zk.5`, `bh-ecvn5w.4`, `bh-0c2k1i.4`). That search is not an enumeration of the 8, and
  the 8 are not reconstructed here. The generated-artifact share of such reconciles is measured
  in the commit-policy ADR (88 reconcile-type commits among 201 touching a guarded artifact,
  from `bh-y6kiac`; a later review recounts it, see that ADR's Amendment 1).
- **`bh-0c2k1i`, a code conflict at finish.** The container was last refreshed from
  `f8b77bd83` (the `bh-00n4zk` landing, commit `803c61dba`). Main then took the `0.54.5` bump
  `b47f03f3c`, the `bh-qxzifj` landing `bd1674c95` and the `bh-vlifoe` landing `7f0058cc2`.
  `bh work finish` aborted with conflicts in `docs/design/config-module-structural-metrics.json`,
  `src/beadhive/schemas/contracts/v2.0.0/inventory.json`,
  `src/beadhive/modules/config/contracts.py` and `src/beadhive/selective_validation.py`
  (`bh-0c2k1i.4`, and the NOTES of `bh-0c2k1i`). The bead frames it as after `bh-vlifoe`
  landed, but `7f0058cc2` changed four docs files only (`git show --stat`). In the range from
  the last refresh to that tip, `git log` finds changes to `selective_validation.py` and
  `contracts.py` only in `bh-qxzifj` commits (`991d43078`, `75bbbbd35`, `3bcfa191b`). So the code
  conflict is two molecules editing the same two hotspot files while the container sat
  unrefreshed; `bh-vlifoe` only fixed where main stood when the reconcile child was filed. The
  fix was a reviewed child, `bh-0c2k1i.4`, which absorbed main through the lifecycle and
  regenerated the generated files by script. Which hours separated the landings is not recorded
  and is not claimed here.
- **Hotspot files touched by parallel molecules.** `selective_validation.py` shows 33 and
  `contracts.py` 59 commits since 2026-12-01 in `git log main --since=2026-12-01 -- <path>` at
  `a880ab53e` (the count includes follow-up commits, so it measures churn, not conflicts). The
  recorded conflicts: `selective_validation.py` in `bh-qxzifj.3` (the `bh-ecvn5w` release lane
  against the `bh-qxzifj` probe) and in `bh-0c2k1i.4` (`bh-qxzifj` against `bh-xx29pj`);
  `contracts.py` in `bh-0c2k1i.4`. Generated artifacts are covered by the commit-policy ADR.
- **`bh-vlre2x` review finding 4.** The independent review of the commit-policy ADR (full text
  is a comment on `bh-vzvy5c`, not on `bh-vlre2x`) found that deleting the three retired
  generated files causes modify/delete conflicts on in-flight branches, at least
  `wt/bead/epic/bh-7oo93`, `bh-cgfj0` and `bh-ym56t`, and that the regenerate tier cannot
  resolve a delete. Amendment 1 A1.8 on the container branch answers it for those three files
  (two steps and a narrow retired-path rule, with step B filed as the held chore `bh-vtvldu`).
- **Finishes held for release scope.** `bh-7ik4ca` records that on 2026-12-20/21 `bh-jur4jg`
  and `bh-00n4zk` were held for 0.54.3 and `bh-qxzifj` for 0.54.4, and states that each hold let
  main drift from the held container and forced reconcile leaves. The bead is the only source
  for the hold reasons; the reconcile leaves it names exist as beads (`bh-jur4jg.3`,
  `bh-00n4zk.3`, `bh-00n4zk.5`, `bh-qxzifj.3`, `bh-qxzifj.5`).

**Operator memory notes.** The rules below that the operator stated as direction (refresh when
main moves; never merge main into a container by hand) are also carried by operator memory notes
named `container-refresh-via-assign` and `early-warning-probe-merge-result`. Those notes are not
repo files and no bead holds them, so this ADR cites them for orientation only (evidence none).

## Policies

### INT-1 Refresh every active container after main moves

- **level:** MUST
- **statement:** MUST: after a landing moves the integration branch, a dispatcher runs the
  lifecycle refresh on every in-progress epic container of the hive, and again right before
  finishing the epic.
- **scope:** paths `**`; changes `any`
- **enforcement:** reminder
- **evidence:** `bh-5vhxhe`
- **note:** The retro in `bh-5vhxhe` says the 8 reconciles grew because containers refreshed
  only at assign, claim or finish; the code read for this ADR shows no refresh at finish, only at
  assign, claim, group claim and `bh work refresh <epic>`. An active container here is an epic
  in progress and kicked off whose container branch exists. The verb is `bh work refresh <epic>`;
  it is a no-op when the container is current, and on a conflict it aborts and lists the
  conflicted paths (INT-3). The tests that exercise the mechanism
  (`tests/test_work_container_refresh_int.py` for assign, claim and group claim;
  `tests/test_work_refresh.py` for the verb) show that a refresh works when run; none checks
  that someone ran it, so this rule is a reminder. `bh-bqx9k2` would report conflicts early
  after each landing and optionally refresh clean containers through the same verb, but it is
  unmerged, so it is a candidate backstop and not one today. The commit-policy ADR amendment
  A1.12 (container branch, not main) says finish never refreshes and proposes the same practice
  of running the verb before finish; this entry agrees with it.

### INT-2 Refresh only through the lifecycle verbs, never merge main into a container by hand

- **level:** MUST
- **statement:** MUST: refresh an epic container only through bh work assign, bh work claim or
  bh work refresh; never merge the integration branch into a container by hand.
- **scope:** paths `**`; changes `any`
- **enforcement:** repo-policy test
  `tests/test_work.py::test_claim_rejects_noncanonical_container_refresh_before_dispatch`
  (it exercises the runtime guard `guard_container_refresh` in `src/beadhive/work_logic.py`);
  backstop
  `tests/test_work_refresh.py::test_refresh_refuses_a_hand_made_refresh_and_leaves_it_unchanged`
- **evidence:** `1a104b3bd`
- **note:** Commits `1a104b3bd` (reject a malformed refresh before dispatch) and `3a1eb1b37`
  (guard it at merge boundaries), both 2026-09-30, added the guard. Their messages carry no
  body; the test helper in `tests/test_work.py` replays what it calls the field-bug subject, a
  hand merge titled `chore(merge): refresh <epic> container from main (829425d9)`. The guard is
  a runtime check that exits 1 at child dispatch, single merge, batch merge, finish and nested
  finish; the named tests, `test_merge_rejects_noncanonical_container_refresh_after_child_dispatch`,
  `test_merge_group_rejects_noncanonical_container_refresh_after_dispatch` and
  `test_nested_finish_rejects_noncanonical_parent_container_refresh` in `tests/test_work.py`
  cover the other boundaries. What it does **not** catch, by reading
  `_refresh_identity_errors`: it checks the subject text, the named branch and upstream, exactly
  two parents and parent ancestry, so a hand merge that uses the exact canonical subject and
  parent order passes (the independent review of the commit-policy ADR made the same point:
  the audit checks subject and parents only). It runs only when a lifecycle operation touches
  the container, so a hand merge that no later `assign`, `claim`, `merge` or `finish` reaches is
  not seen; and it does not look at a leaf branch, where absorbing main in a reviewed reconcile
  child is the allowed route (INT-3). Nothing in the tree stops the raw `git merge` itself.

### INT-3 Resolve a refresh conflict in a reviewed child, then record the refresh

- **level:** MUST
- **statement:** MUST: when a lifecycle refresh conflicts, resolve it in a reviewed reconcile
  child that absorbs the integration branch, regenerate generated files with their script, and
  then run bh work refresh to record the canonical refresh bubble.
- **scope:** paths `**`; changes `any`
- **enforcement:** repo-policy test
  `tests/test_work_refresh.py::test_finish_refusal_on_absorbed_container_names_the_refresh_verb`
  (it exercises `epic_history_policy` and `SPINE_LEAVES_RANGE` in `src/beadhive/work_logic.py`)
- **evidence:** `bh-0c2k1i.4`
- **note:** The incident is the `bh-0c2k1i` finish above: the reconcile child `bh-0c2k1i.4`
  absorbed main and regenerated the generated files by script, as its description requires.
  The named test builds the absorbed shape (a reconcile child merged, container holds main only
  through it, no refresh bubble) and shows both `bh work submit <epic>` and `bh work finish
  <epic>` refuse with the spine message and name `bh work refresh <epic>`. It does **not**
  check that the child was reviewed (the review gate does that), that conflicted generated files
  were regenerated and not hand-edited (INV-4, a review-attestation item), or that the reconcile
  was needed at all. A refresh conflict on a code file such as `contracts.py` still needs a
  person to merge both sides; no check reads the resolution. The commit-policy ADR's regenerate
  tier (`bh-eceyr0`, in progress) is intended to clear generated-only conflicts without a child;
  mixed conflicts, as in `bh-0c2k1i`, stay with this policy.

### INT-4 Sequence molecules that edit the same hotspot file

- **level:** SHOULD
- **statement:** SHOULD: before kicking off or dispatching a molecule that edits a hotspot file,
  check the other in-progress molecules for edits to the same file and land them in sequence,
  or record the reason for running them in parallel.
- **scope:** paths `src/beadhive/selective_validation.py`,
  `src/beadhive/modules/config/contracts.py`, `src/beadhive/schemas/contracts/v2.0.0/**`,
  `docs/design/config-consumer-migration-ledger.json`; changes `modify`
- **enforcement:** review-attestation item
- **evidence:** `bh-0c2k1i.4`
- **note:** The hotspot list is the two code files from the incidents plus the guarded
  generated artifacts that conflicted in them (the generated ones also have the regenerate
  route of the commit-policy ADR). The list is a starting set; extend it when a conflict names
  another file. The reviewer attests that the dispatcher listed the other in-progress
  containers and children touching the same file and chose an order. The advisory check that
  exists is the `file-overlap` estimator (`release.conflict_estimator`), used by
  `schedule.start_gate` from `bh work schedule`. It does **not** meet this rule: it compares
  `path:` labels of beads within one epic's open children, never across molecules; it only
  defers a bead and never refuses; `impl__apply_start_gating` in `src/beadhive/work_dispatch.py`
  (called through the `_apply_start_gating` wrapper in `src/beadhive/work.py`) returns
  early when `release.strategy` resolves empty, and whether the default
  (`stable-versioning` in the contract, an empty default at that call site) activates it was
  not verified; and two recent hotspot beads read for this ADR, `bh-xx29pj` and `bh-k4g7z0`,
  carry no `path:` label, so the estimator would report LOW for them. The claim-time module
  overlap warning in `src/beadhive/open_overlap.py` is for `open` multi-writer hives only, maps
  files to modules, and also never refuses. Level is SHOULD because there is no cross-molecule
  check to rely on and some overlaps are accepted on purpose.

### INT-5 Do not hold a finished molecule off main to control release scope

- **level:** SHOULD
- **statement:** SHOULD: land an approved molecule as soon as it is ready rather than holding
  its finish to control what a release contains; pending the operator decision on cutting
  releases at a chosen commit.
- **scope:** paths `**`; changes `any`
- **enforcement:** reminder
- **evidence:** `bh-7ik4ca`
- **note:** **Pending.** The operator has not decided between holding finishes and cutting a
  release at a chosen commit or from a release branch; `bh-7ik4ca` asks for that verdict and an
  ADR or amendment of the release ADRs, and files implementation beads only on a GO. Until it
  is decided this entry is a SHOULD and a reminder, and it creates no requirement on the
  release lane. If the operator decides to keep holding finishes, the rule becomes: a held
  container is refreshed after every landing (INT-1) and its finish is re-checked against main
  before it is released. Nothing blocks a hold today; no test or script reads which finishes
  are being held, so there is no check to name. The cost claim (each hold forced reconcile
  leaves) is the bead's statement of the operator's observation; the reconcile beads that
  follow the held molecules are listed in the Context.

### INT-6 Delete a tracked file in two steps after scanning in-flight branches

- **level:** MUST
- **statement:** MUST: before a change deletes a tracked file, list every unlanded work branch
  that modifies it, stop the file's writers and readers first, and delete it only after those
  branches have landed or been told to drop it.
- **scope:** paths `**`; changes `delete`
- **enforcement:** review-attestation item
- **evidence:** `bh-vzvy5c`
- **note:** Evidence is finding 4 of the independent review, a comment on `bh-vzvy5c`
  (the bead text also repeats it in the `bh-vlre2x` description). It names three containers;
  Amendment 1 A1.8 (container branch) counts three containers and three open leaves on its
  2026-12-22 scan. A delete conflicts because git reports modify/delete on every branch that
  edited the file; the lifecycle refresh aborts on it (`refresh_container` lists the conflicted
  paths; `test_refresh_conflict_refuses_aborts_and_lists_paths` in `tests/test_work_refresh.py`
  covers a content conflict). In a throwaway repository built in the scratchpad, a branch that
  edited a file merged cleanly when main only renamed it (git followed the edit to the new path),
  while a deletion on main left `UD` and `CONFLICT (modify/delete)`. That test used a small
  file with a high similarity; whether a rename with heavy edits still merges is not verified,
  so the policy scopes on delete only. Moves are out of scope because a rename merges cleanly
  with in-flight edits in the case tested; a move that rewrites most of a file should be treated
  as a delete by the reviewer.
  The two-step shape (stop using the file, wait for hosts and branches, then delete) is decided
  for the three retired generated files in A1.8 and in held chore `bh-vtvldu`; this policy
  generalises it and adds no other file to that rule. The reviewer attests that the scan was run
  and recorded on the bead. Nothing checks it mechanically: the scan is a manual `git` query
  over `wt/` branches, and the retired-path rule of A1.8 is a code constant naming three paths.

### INT-7 A moved or deleted test is updated in the probe manifest in the same change

- **level:** MUST
- **statement:** MUST: when a test module named in tests/stateful_probe.toml is moved or deleted,
  update the manifest in the same change.
- **scope:** paths `tests/stateful_probe.toml`, `tests/test_*.py`; changes `delete`, `modify`
- **enforcement:** repo-policy test
  `tests/test_stateful_probe.py::test_the_repo_manifest_parses_and_names_existing_policy_tests`
- **evidence:** `none`
- **note:** No incident bead records a stale manifest entry; the rule comes from reading
  `select` in `src/beadhive/modules/work/application/stateful_probe.py`, which keeps only the
  group tests that exist at head, so a moved or deleted test named in a policy group is silently
  dropped from the probe and stops running at check and submit. The named test fails when a
  listed test file is missing, so the rename is caught, but it checks the `tests` lists of the
  policy groups only: it does not check the `when` globs, the top-level `tests` and `exclude`
  patterns, or that a renamed file was added back under the new name. It is also late:
  `tests/test_stateful_probe.py` is in no policy group of the manifest, so it is not
  selected by the probe unless that file itself changes (it is expected to run in the full
  stateful key; not verified), not when only the manifest
  or a listed test moves. Other registries that name tests (the wall-clock and data-read
  allow-lists) report stale entries through their own scripts; they are not read for this entry.

## Decision

Adopt INT-1 to INT-7 as policies in the shared format. INT-1, INT-2 and INT-3 state the refresh
duties the operator gave; only INT-2, INT-3 and INT-7 have a check that fails on a violation.
INT-4 and INT-6 are review-attestation items, INT-1 and INT-5 reminders. INT-5 is pending the
operator decision recorded in `bh-7ik4ca` and withdraws or hardens when that verdict lands. No
policy adds a requirement on the release lane, on config keys or on the validator, and INT-6
leaves Amendment 1 of the commit-policy ADR as the authority for the three retired files.

## Counts

| Class | Enforcement | Policies | Count |
|---|---|---|---|
| Deterministic | repo-policy test | INT-2, INT-3, INT-7 | 3 |
| Judgment | review-attestation item | INT-4, INT-6 | 2 |
| Judgment | reminder | INT-1, INT-5 | 2 |
| **Total** | | | **7** |

Deterministic: 3. Judgment: 4 (2 review-attestation items, 2 reminders). MUST: 5. SHOULD: 2
(INT-4, INT-5; INT-5 pending). Level is independent of enforcement: INT-1 is a MUST with only a
reminder behind it.

## Consequences

- A loader reads seven entries and passes each statement to `actual adr new --policy`.
- INT-1 stays a reminder until something reports a moved main against every active container.
  `bh-bqx9k2` is that candidate; landing it moves INT-1 to a probe-backed entry, as an amendment
  to this ADR.
- INT-2 and INT-3 guard the shape of a refresh, not the hand-resolution of a code conflict; a
  hotspot conflict still costs a reviewed child, which is why INT-4 asks for sequencing before
  the second molecule starts.
- INT-4 has no cross-molecule check. A check that compares the changed paths of in-progress
  containers would turn it from a review item into a probe; that is a follow-up, not part of
  this ADR.
- INT-5 changes status when `bh-7ik4ca` is decided.

## Unverified claims

- The 8 reconciles of 2026-12-21 are not listed in any bead; the Context does not reconstruct
  them.
- Whether the `file-overlap` start gate is active under default configuration (INT-4).
- Whether `bh-bqx9k2` implements what its description says; only its description was read.
- Whether a heavily edited rename merges cleanly (INT-6); only a small, high-similarity rename
  was tried, in a throwaway repository.
- That a hand merge with the exact canonical subject and parents passes the guard (INT-2) is
  from reading `_refresh_identity_errors`; no test or run was made of that case.
- The hold reasons and their cost (INT-5) are taken from `bh-7ik4ca`; no other record found.
- The unanchored independent review the bead asks for is recorded on the bead by the reviewer,
  not by this document.
