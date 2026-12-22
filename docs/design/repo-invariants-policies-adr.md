# ADR: Repo test and code invariants as loadable policies

**Status:** Proposed 2026-12-22, for operator acceptance. Bead `bh-dzzefl`, under `bh-5og32i`
(development-practice policy ADRs from the 2026-12-21 retro).

> This ADR does two things. It **defines the shared Policies-section format** that the config,
> trust, integration and review policy ADRs reuse, and it **encodes eight invariants** about
> repo tests and code in that format. It changes no product code. Every enforcement path named
> below was checked to exist in the tree when this was written.
>
> **Related:** [Generated artifacts: commit policy](generated-artifacts-commit-policy-adr.md)
> changes which generated files are committed. It does not change INV-3 or INV-4, which apply
> to whichever generated artifacts stay committed.

## Context

On 2026-12-21, 12 of 30 beads were repairs. Most rules that would have prevented them lived only
in failures, operator memory notes and agent briefs, so developers and reviewers were not told
them. The operator's direction of 2026-12-22 is to write those rules as ADRs that a convention
checker can load: an optional Actual AI adapter, and the built-in rules registry, read the same
files. The registry and port design is decided separately (spike molecule `bh-n2i3i5`); these
ADRs give it real rules to model.

This ADR covers the invariants of the repo's own tests and code. Four sibling ADRs (config, trust,
integration, review) use the format defined here.

## Policies format (shared by every policy ADR)

A policy ADR contains one section titled `## Policies` that holds one entry per rule. A loader
matches the heading line exactly, `## Policies` (a level-2 heading with that whole text), and not
a prefix: `## Policies format` or `## Policies (draft)` is not the section. The section ends at
the next level-2 heading. The format is fixed so a loader can parse it and so a statement can be
passed to `actual adr new --policy`
unchanged.

### Fields

| Field | Required | Meaning |
|---|---|---|
| `id` | yes | `<PREFIX>-<n>`, stable, never reused, never renumbered. Each ADR owns one prefix: this ADR uses `INV`; the others use `CFG`, `TRU`, `INT` and `REV`. Retire a policy by marking it `Withdrawn` in its entry, not by deleting it. |
| `level` | yes | How binding the rule is, independent of how it is enforced. `MUST`: the rule holds for every change in scope, and a violation is a defect to fix before the change lands, whether or not a machine catches it. `SHOULD`: a change may depart from the rule when it states a reason. |
| `statement` | yes | One sentence, imperative, starting with the level word and a colon: `MUST: ...`. It must make sense with no other context, because a loader passes it verbatim as `actual adr new --policy "MUST: ..."`. No double quotes inside it. |
| `scope` | yes | Two parts: `paths` (repo-relative globs) and `changes` (any of `add`, `modify`, `delete`, or `any`). The policy applies to a change only when it touches a matching path with a matching change type. |
| `enforcement` | yes | The class: exactly one of `repo-policy test`, `review-attestation item`, `reminder`. For a repo-policy test, give the primary check (the one that fails on a violation) with its path, and the test name where there is one; add at most one `backstop` path when a second, weaker or later check also covers the rule. The class is set by the primary check. |
| `evidence` | yes | The incident bead id or commit sha that motivated the rule. If no bead or commit exists, write `none` and describe the source in the entry's note. |

### Deterministic versus judgment

- Level and enforcement are independent. `level` says how binding the rule is; `enforcement`
  says how a violation is found. A `MUST` with only a `reminder` is allowed, and means that
  nobody yet blocks a violation mechanically.
- A policy is **deterministic** if and only if its enforcement is a **repo-policy test**: a
  pytest test, or a check script that a gate lane runs and that fails the lane. A machine
  decides, with no reading of intent. These are the candidates for the registry's repo-policy
  key.
- A policy is **judgment** if its enforcement is a **review-attestation item** (a reviewer
  attests it explicitly) or a **reminder** (the rule appears in briefs and role skills, and
  nothing blocks a violation). If nothing enforces a rule, it is a reminder; an entry never
  claims a test that does not exist.

### Entry template

Each entry is a level-3 heading `### <id>` followed by this list. Keep the field names exactly,
so a loader can split on them. A field value may wrap onto indented continuation lines (the
markdown line limit is 100); a loader joins them with single spaces.

```markdown
### <PREFIX>-<n> <short title>

- **level:** MUST | SHOULD
- **statement:** MUST: <one sentence>
- **scope:** paths `<glob>[, <glob>...]`; changes `add|modify|delete|any`
- **enforcement:** repo-policy test `<path>[::<test name>]`[; backstop `<path>`] | review-attestation item | reminder
- **evidence:** `<bead id or commit sha>`
- **note:** <optional: what the incident was, and companion checks>
```

### Worked example

```markdown
### XYZ-1 No wall-clock waits in tests

- **level:** MUST
- **statement:** MUST: a test never waits on real time to make time pass; use an injected clock
  or a readiness handshake.
- **scope:** paths `tests/**/*.py`; changes `add`, `modify`
- **enforcement:** repo-policy test `scripts/check_test_wall_clock.py`
- **evidence:** `bh-zbn8a`
- **note:** Illustration only, with the fake id `XYZ-1`: a loader parses just the Policies
  section of an ADR, so this entry is not a policy. The guard fails on `time.sleep`.
```

A loader turns that entry into this command (one line; shown wrapped here):

```sh
actual adr new --policy \
  "MUST: a test never waits on real time to make time pass; use an injected clock or a \
readiness handshake."
```

When an ADR has a policy whose statement needs a quotation mark, rewrite the statement; do not
escape it.

## Policies

### INV-1 Declare every checkout read in a test

- **level:** MUST
- **statement:** MUST: a test that reads the checkout as data declares it with the reads_repo marker
  and the narrowest honest path globs.
- **scope:** paths `tests/**/*.py`, `tests/harness/data_read_guard.py`; changes `add`, `modify`
- **enforcement:** repo-policy test `tests/harness/data_read_guard.py` (runtime guard, primary);
  backstop `scripts/check_data_read_anchors.py`
- **evidence:** `bh-00n4zk.4`
- **note:** Two incidents of the same class: a test read the checkout with no declaration, and
  the guard failed a lane. A third bead, `bh-jur4jg.4`, is not an example: its 8 doctor errors
  were a guard false positive (a sqlite `file:` URI under pytest's tmp dir was classified as a
  cwd-relative checkout path; fixed by `file:` URI normalization in `sqlite_database_path` in
  the guard) and its Hypothesis error was fixed in the test, not by declaring `reads_repo`.
  - `bh-00n4zk.4`: a GHA stateful shard failed one teardown error because
    `tests/test_validate_leg_seed.py` spawned `scripts/validate_leg_seed.py` in the checkout, which
    counts as a read of `**`. The fix is `reads_repo(paths=["**"])`, as
    `tests/test_attest_rust_key.py` does for spawned scripts.
  - `bh-ecvn5w.5`: a remote stateful shard failed one teardown error because
    `tests/test_release_lane.py::test_recover_apply_ends_the_lane` read `src/beadhive/release.py`
    unmarked.
  - Two checks cover this rule, and they are not equivalent.
    - The **data-read guard** `tests/harness/data_read_guard.py` (tests in
      `tests/test_data_read_guard.py`) is the primary enforcement and the check that fails on a
      violation. It catches unmarked and out-of-glob reads, including both incidents above. It runs
      in `enforce` mode in
      the `stateful-native` recipe of the `justfile` and in the `stateful-probe` recipe (the
      selected subset run at check and submit), so a violation surfaces in the stateful lane or
      probe and not in the unit lane.
    - The **static backstop** `scripts/check_data_read_anchors.py` (run by
      `architecture-structural-check`; its tests are `tests/test_check_data_read_anchors.py`)
      fails a test module that anchors on the repository root and declares no marker. It does
      **not** catch the incidents above: a spawned script that counts as a `**` read, or a read
      of `src/beadhive/release.py` by a path that is not a root anchor. It also exempts 49
      pending modules listed in `tests/data_read_anchor_allowlist.toml`. That list is a standing
      ratchet (an entry that no longer needs it is reported stale and must be deleted, so it only
      shrinks); its original owner `bh-52i1pm` is closed and left those modules pending, and no
      open bead owns draining it.
    - The backstop runs in the structural gate on every change; the guard is the stronger, later
      check.
  - A spawned repo script, `bh`, `python -m beadhive` or recipe-running `just` needs
    `paths=["**"]`. Never declare `reads_host` to cover a checkout read. The full procedure is in
    [Test process policy](../TEST_PROCESS_POLICY.md), "Tests that read the checkout as data".

### INV-2 No undocumented repo-hidden roots or .lock literals

- **level:** MUST
- **statement:** MUST: product code puts Beadhive-owned repo-private state below the .bh directory
  and adds a hidden-root or .lock path literal only through an exact owned exception in the
  private-path policy test.
- **scope:** paths `src/beadhive/*.py`, `tests/test_private_path_policy.py`; changes `add`, `modify`
- **enforcement:** repo-policy test
  `tests/test_private_path_policy.py::test_no_undocumented_repo_hidden_roots_outside_bh`
- **evidence:** `5ef87c0da`
- **note:** The test scans `src/beadhive/*.py` with an AST walk and fails on any static path
  literal that starts with a hidden root (a `.name/` or `.name` segment) other than `.bh`, unless
  `(module, function, path)` is in the exact ownership list in that file. The `.lock` literal is
  one case of the same rule: the exceptions for `.lock` are exact, one per function
  (`hq_beadyard.py` `_sql_adoption_lock`, `validation_uv_reclaim.py` `cache_in_use`). Commit
  `5ef87c0da` is a real instance: `cache_in_use` opens uv's own `.lock` inside the uv cache
  directory, which is not repo-private state, so it needed an exact exception. The roots and
  their owners are in [Private-path inventory](private-path-inventory.md).

### INV-3 Generated evidence stays current

- **level:** MUST
- **statement:** MUST: every checked-in generated evidence artifact matches what its generator
  produces for the current checkout before the change lands.
- **scope:** paths `docs/design/config-consumer-migration-ledger.json`,
  `docs/design/config-module-evidence.json`, `docs/design/attest-catalog-snapshot-v1.json`,
  `docs/design/transport-projection-inventory-v1.json`, `docs/design/module-inventory-v1.json`,
  `scripts/check_generated_evidence.py`; changes `any`
- **enforcement:** repo-policy test set: `tests/unit/modules/config/test_dependency_ledger.py`,
  `test_structural_metrics.py` and `test_module_evidence.py` in that directory; backstop
  `architecture-structural-check` (justfile)
- **evidence:** `bh-2kodj`
- **note:** Stale generated evidence was the most common red result of the stateful lane
  (`bh-2kodj`): a change forgot to regenerate a ledger, metrics file, module evidence count or
  native impact map, and a test found it 12-15 minutes into the lane. Enforcement is per
  artifact. The config artifacts are checked by `test_dependency_ledger.py`,
  `test_structural_metrics.py` and `test_module_evidence.py` in
  `tests/unit/modules/config/`. The module inventory, transport inventory, operation catalog,
  native impact map and daemon OpenAPI are checked by `--check` steps of
  `architecture-structural-check` in the `justfile`. The attest catalog snapshot is checked by
  `scripts/check_native_impact_map.py` (`snapshot_catalog_errors`), which that recipe runs, and
  by `tests/test_native_impact_map.py` and `tests/test_generate_attest_catalog_snapshot.py`. The
  fast pre-check `scripts/check_generated_evidence.py` (recipe
  `generated-evidence-check`, about 20 seconds) runs all of these generators in one pass; it is an
  early warning, not a gate step, and its own tests are `tests/test_check_generated_evidence.py`.
  It names the generator to re-run. The commit-policy ADR linked above stops committing
  `docs/design/config-module-structural-metrics.json`, so it is deliberately not in scope; the
  rule applies to the artifacts that stay committed.

### INV-4 Regenerate generated artifacts with their script, never by hand

- **level:** MUST
- **statement:** MUST: a generated artifact changes only by running its generator; never edit a
  generated file by hand.
- **scope:** paths `docs/design/*.json`, `scripts/generate_*.py`, `scripts/render_*.py`; changes
  `modify`
- **enforcement:** review-attestation item
- **evidence:** `none`
- **note:** The stale-evidence incident `bh-2kodj` motivates INV-3, not this rule; no bead
  records a hand-edited generated file. INV-3 catches a stale artifact but cannot tell a hand edit
  that happens to match the generator's
  output from a regenerated file, and some artifacts have no checker. The reviewer
  attests that every changed generated file has a matching generator run in the change (for
  example the diff of the generator inputs, or the generator named in the commit body). A
  hand-edited file that INV-3 passes is allowed to merge only through this attestation.

### INV-5 No wall-clock waits in tests

- **level:** MUST
- **statement:** MUST: a test never waits on real time to make time pass; use an injected clock
  or a readiness handshake, never a sleep or a retry loop.
- **scope:** paths `tests/**/*.py`; changes `add`, `modify`
- **enforcement:** repo-policy test `scripts/check_test_wall_clock.py`
- **evidence:** `bh-zbn8a`
- **note:** `bh-zbn8a` is the bead that added the guard (it records no incident). The operator's
  rule dates from 2026-10-09 and was reaffirmed on 2026-12-20, after the push gate of `main`
  failed twice on one-second authority windows under load. A separate incident, the
  2026-12-20 `bh work finish bh-kaef4i` that went red in the root-composition key under host
  load, is tracked by `bh-zy8cwr` (timing sweep 2), which covers the remaining timing flakes.
  `scripts/check_test_wall_clock.py` parses `tests/**` with the stdlib AST and
  fails on a `time.sleep` or `asyncio.sleep` with a non-zero wait and on an assert that compares
  a measured duration to a bound. It does not detect a retry loop: that half of the rule is
  judgment, left to review. An accepted wait needs a reasoned entry in
  `tests/wall_clock_allowlist.toml`, and a stale entry fails, so the list only shrinks. Tests
  that measure elapsed time are `@pytest.mark.perf`, deselected from every gate lane. The guard
  runs in `architecture-structural-check`; its own tests are
  `tests/test_check_test_wall_clock.py`. Which clock to use is in
  [Test process policy](../TEST_PROCESS_POLICY.md), "Time in tests".

### INV-6 Code with a deadline takes an injected clock

- **level:** SHOULD
- **statement:** SHOULD: code that has a deadline, expiry, poll, backoff or wait takes an injectable
  clock so its tests can step time.
- **scope:** paths `src/beadhive/**/*.py`; changes `add`, `modify`
- **enforcement:** review-attestation item
- **evidence:** `bh-zy8cwr`
- **note:** The wall-clock guard in INV-5 sees only tests. Product code that reads
  `time.time()`, `time.monotonic()` or sleeps directly forces a test to wait or to patch the
  process clock, and no script can tell whether a seam was possible. A reviewer bounces direct
  clock reads in code paths that tests exercise when an injected clock (the `StateClock` seam, or
  the `stop(wait_s)` and `clock`
  parameters of `SessionRenewer.run` in `src/beadhive/hq_sql_session.py`) is possible. Level is
  SHOULD because some code has
  no seam yet.

### INV-7 Commit work in progress; never use git stash

- **level:** MUST
- **statement:** MUST: in a bh worktree commit work in progress or use bh work refine; never run git
  stash, and never pop or drop a stash entry you did not create.
- **scope:** paths `**`; changes `any`
- **enforcement:** reminder
- **evidence:** `bh-vx6qni.4`
- **note:** On 2026-12-07 the developer of `bh-vx6qni.4` ran `git stash pop` and popped the entry
  of another worktree (the `wt/bead/issue/bh-ohzms` branch), because every linked worktree shares
  one `refs/stash`. The pop conflicted, so git kept the entry and nothing was lost. The incident
  itself is recorded in the operator
  memory note `no-git-stash-in-worktrees`, not in a bead. Nothing blocks the command:
  `src/beadhive/safety.py`
  only reports stash entries when it scans a repo, and no test forbids the call. So this is a
  reminder. It is not yet carried by any brief or role skill in the repo or the bh plugin (a
  search finds no mention of `git stash` there); only the operator memory note carries it. Adding
  it to the developer and dispatcher briefs and skills is a follow-up that this ADR requires
  before the reminder counts as delivered.

### INV-8 Probes and tests use planted dummy secrets, names only

- **level:** MUST
- **statement:** MUST: a test or probe that checks environment scrubbing, subprocess environment or
  leak detection uses planted dummy variables and reports variable names only; never dump or write a
  real environment.
- **scope:** paths `tests/**/*.py`, `scripts/**`; changes `add`, `modify`
- **enforcement:** reminder
- **evidence:** `none`
- **note:** On 2026-12-02 reviewer probes twice wrote real session secrets to disk or output: an
  environment dump from a plugin's version probe, and a `pytest -l` reproduction whose frame held
  real values. `scripts/hermetic.sh` passes the host environment through, so the fence is not a
  secrets boundary. No bead or commit records the incident; the source is the operator memory
  note `probe-secrets-planted-only`. Tests that check leak handling already plant values (for
  example `tests/test_fence_data.py` and `tests/test_config_leak_guard_int.py`), but no test
  forbids a new probe from reading the real environment, so this is a reminder. Every developer
  and reviewer brief that touches env, subprocess or leak checks carries the rule.

## Decision

Adopt the Policies format above as the shared format, and adopt INV-1 to INV-8 as policies. The
four sibling ADRs follow the format with their own id prefixes. A policy is only as strong as its
enforcement field: the registry treats the four deterministic policies as candidates for the
repo-policy key and the four judgment policies as review-attestation items or reminders.

## Counts

| Class | Enforcement | Policies | Count |
|---|---|---|---|
| Deterministic | repo-policy test | INV-1, INV-2, INV-3, INV-5 | 4 |
| Judgment | review-attestation item | INV-4, INV-6 | 2 |
| Judgment | reminder | INV-7, INV-8 | 2 |
| **Total** | | | **8** |

Deterministic: 4. Judgment: 4 (2 review-attestation items, 2 reminders). MUST: 7. SHOULD: 1. Level
is independent of enforcement: INV-7 and INV-8 are MUST with only a
reminder behind them.

## Consequences

- A loader can read the eight entries and pass each statement to `actual adr new --policy`.
- INV-7 and INV-8 stay reminders until something can block them (a hook on `git stash` in a bh
  worktree; a probe linter). Moving one to a repo-policy test is an amendment to this ADR.
- INV-1 is enforced late: the data-read guard runs in `enforce` mode only in the stateful lane.
  The static backstop catches only modules that anchor on the repo root.
