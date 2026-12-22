# Release cut at a chosen commit ADR: land when ready, scope a release by its cut point

**Status:** accepted · **Date:** 2026-12-22 · **Decision bead:** `bh-7ik4ca` ·
**Supersedes:** nothing · **Would amend, if accepted:**
[remote-verdict-trust-adr.md](remote-verdict-trust-adr.md) Amendment RX (the "R is the
integration branch's tip" clause of R1, and the release push's tip check under RX.6),
[attested-green-adr.md](attested-green-adr.md) ("Release orchestration", the push line), and
[RELEASE-BUMP.md](../RELEASE-BUMP.md) (where `just bump` runs and what `just release` pushes).
**Related:**
[generated-artifacts-commit-policy-adr.md](generated-artifacts-commit-policy-adr.md) (epic
`bh-vlre2x`), [MOLECULE-MEASURES.md](../MOLECULE-MEASURES.md) (`bh-wu14wx`), the container
probe (`bh-bqx9k2`), the release lane (epic `bh-ecvn5w`, bead `bh-7yqvzp`).

This ADR records a decision the operator has not made yet. It proposes **no implementation**:
no code, config key or bead follows from it until the verdict at the end is recorded.

**Evidence marks.** **[V]** a fact verified on this tree (`67a0abda0`, 2026-12-22) at the path
cited. **[M]** measured from bead rows or git history with the command named. **[I]** an
inference from verified facts. **[A]** an assumption that an implementation must check first.

---

## 1. Context: holding finishes is how release scope is controlled today

### 1.1 What happened on 2026-12-20/21

To keep work out of a release, the operator held molecule finishes: `bh-jur4jg` and `bh-00n4zk`
were held for 0.54.3, and `bh-qxzifj` was held around the 0.54.4 cut (the bead's wording). Each
held container sat while `main` moved under it (other landings and the bump commits), and each
then needed reconcile leaves before it could land.

Times are PST. Bump times come from `git log --first-parent main`. Leaf times come from
`scripts/molecule_measures.py --json` over the three molecules. **[M]**

| When | Event |
|---|---|
| 12-20 21:36 | `bh-jur4jg`: last planned leaf closed (`bh-yogi05`) |
| 12-21 12:13 | `bump: version 0.54.2 → 0.54.3` (`bf4b493d8`) |
| 12-21 12:56 | `bh-jur4jg.3` and `bh-00n4zk.3` filed: reconcile each container with main |
| 12-21 13:56 | `bh-jur4jg.4` filed: a failure fix (data-read guard) |
| 12-21 14:37 | `bh-00n4zk`: last planned leaf closed (`bh-yorvtd`) |
| 12-21 17:32 | `chore(merge): molecule bh-jur4jg` (`fec0a3dc3`), about 20 h after its planned work |
| 12-21 17:48 | `bh-00n4zk.5` filed: absorb main again |
| 12-21 18:52 | `bh-qxzifj`: its one planned leaf closed (`bh-k4g7z0`) |
| 12-21 19:51 | `bump: version 0.54.3 → 0.54.4` (`8b0b4b566`) |
| 12-21 20:32 | `bh-qxzifj.3` filed: "absorb main v0.54.4" |
| 12-21 21:14 | `bh-00n4zk.6` filed: "absorb v0.54.4 main" |
| 12-21 21:46 | `chore(merge): molecule bh-00n4zk` (`f8b77bd83`) |
| 12-21 21:59 | `bh-qxzifj.5` filed: "absorb main f8b77bd83" (the `bh-00n4zk` landing) |
| 12-21 22:10 | `chore(merge): molecule bh-qxzifj` (`bd1674c95`) |

Per molecule, from the same script **[M]**:

| Molecule | Leaves | Repairs (reconcile + fix) | Planned work | Integration tail |
|---|---|---|---|---|
| `bh-jur4jg` | 5 | 2 (1 + 1) | 7.2 h | 20.1 h |
| `bh-00n4zk` | 10 | 4 (3 + 1) | 22.5 h | 7.3 h |
| `bh-qxzifj` | 4 | 3 (2 + 1) | 1.2 h | 3.5 h |

The 2026-12-21 retro over seven molecules counted **12 repair leaves of 30 (40%): 8 reconciles
and 4 failure fixes**. `tests/test_molecule_measures.py` replays it (MOLECULE-MEASURES.md,
"The 2026-12-21 retro, reproduced"). **[V]** Six of the eight reconciles belong to the three
held molecules. **[M]**

What cannot be measured: how many of those reconciles a hold *caused* rather than ordinary
concurrency, since other molecules also landed during each window. Reconcile titles name what
moved (two name v0.54.4), not why the container was still open. MOLECULE-MEASURES.md has no
"hold" phase: `approval_hold` is the wait *before* kickoff, so a held finish is counted inside
`integration_tail`. **[V]** That a hold widens the window, and so the chance of a conflict, is
**[I]**.

### 1.2 Why a hold is today's only scope control

Today a release always publishes `main`'s tip:

- `just bump` (`justfile:1402-1405`) runs `scripts/release_transaction.py bump`. It refuses a
  dirty tree, then commits exactly one bump commit B on `HEAD`. B must have `HEAD` as its only
  parent and must change exactly `RELEASE_FILES` (`release_transaction.py:17-25`, `:375-390`).
  **[V]**
- The release-exact read binds R (the commit before B) to the tip:
  `_release_candidate` returns no candidate, "reading the local ledger only", when R is not the
  integration branch's tip (`src/beadhive/release.py:639-660`). Amendment RX defines R as a
  commit that "must be the local integration branch's tip" (Terms,
  `remote-verdict-trust-adr.md:1723`), and R1 requires that "at read time R is still the local
  integration branch's tip" (`:1796-1797`). The host key
  `release.preflight_defers_to_push` applies only when "R is the integration branch's tip"
  (RELEASE-BUMP.md:193). **[V]**
- `just release` (`justfile:1471-1477`) checks that the tag targets `HEAD`
  (`release_transaction.py:131-136`). It then pushes the local branch `main` and the tag in one
  `git push --atomic` (`scripts/push-main.sh:126-161`, which pushes `refs/heads/main` by name).
  Under step 2 the release push read requires the tag to name the integration branch's tip
  (`_release_push_target`, `release.py:1668-1690`). **[V]**

So whatever has landed on `main` by the bump is in the release. Whatever lands between the bump
and the push either moves `main` past B, which makes the tag no longer `HEAD` so `just release`
refuses, or has to wait. **[I]** from the checks above. A finish that must not ship has only one
option: do not land it. That is the hold.

A hold has a second cost besides drift. A release that is abandoned after other work lands on
top of its bump leaves a dead bump commit on `main`. `c8a9e4e04 bump: version 0.54.0 → 0.54.1`
is on `main`'s first-parent chain. There is no `v0.54.1` tag, and CHANGELOG.md says "0.54.1 was
never published; its changes ship in 0.54.2". **[V]** (`git tag -l 'v0.54*'`, `CHANGELOG.md:97-99`)

### 1.3 Facts about the release path that any option must respect

| Fact | Where | Mark |
|---|---|---|
| The release workflow runs on a `v*` tag push and checks out that tag (`github.ref`), wherever `main` is | `.github/workflows/release.yml:3-5`, `:69`, `:83-99` | [V] |
| The tagged tree must carry the version: `sync-shim-version.py --check --tag` runs on the tag | `release.yml:91-99` | [V] |
| `latest` only fast-forwards: it refuses a tag that does not descend from the current `latest` | `release.yml:976` | [V] |
| `stable` promotion refuses a tag that does not descend from `stable` | RELEASE-BUMP.md, "Promoting `stable`" (fast-forward row) | [V] |
| The pre-push hook gates only a push that updates `refs/heads/main`, and it gates the sha pushed *to* it, not the local tip. A push with no `refs/heads/main` update, such as a tag alone, exits 0 ungated | `scripts/main-push-gate.sh:74-83` | [V] |
| The step 2 release-push skip needs exactly one tag in the push and the release-push record | `main-push-gate.sh:103-107` | [V] |
| A non-shared hive keeps local `main` ahead of origin by many landings: "the normal hold-main flow" | RELEASE-BUMP.md:54 | [V] |
| The leg-cache seed is dispatched on `refs/heads/main` after the release push and seeds the pushed tree | RELEASE-BUMP.md:418-427, `validate-seed.yml:65-71` | [V] |
| The release lane is held from B's release-exact dispatch to the end of the release push, keyed on B; only *remote* dispatches from this frame wait | RELEASE-BUMP.md:166-178 | [V] |
| `bh release recover --apply` restores the pre-bump tip and deletes the local tag | RELEASE-BUMP.md, "When B's run comes back red" | [V] |
| The container probe runs after a bead merge, a molecule finish and a batch merge onto the integration branch (`work_merge.post_land_container_probe`). The bump is a `cz` commit, not a landing | bead `bh-bqx9k2` notes; `src/beadhive/modules/work/application/container_probe.py` | [V] probe sites; [I] bumps are not probed |

## 2. Terms

- **C, the cut commit.** The commit a release is scoped to. It is on local `main`'s
  first-parent chain, so it is a landing (a `chore(merge): ...` bubble or a bump), never the
  middle of a molecule.
- **B, the release commit.** The bump commit `cz bump` writes on C. It is single-parent and
  changes only `RELEASE_FILES`, as today. The tag names B.
- **T, main's tip.** It may be ahead of C.
- **M, the back-merge.** A `--no-ff` merge of B into local `main`, needed only when T ≠ C.
- **Release ref.** A local branch holding B (name open, for example `release/vX.Y.Z`).

## 3. Options

### Option A: status quo, hold finishes

The release is `main`'s tip. Scope is controlled by not landing.

- **Evidence.** Section 1. Holds overlapped six of the eight retro reconciles and a 20.1 h
  integration tail. **[M]** Landings must also pause between bump and release push. **[I]**
- **Impact.** No tooling or trust change. History stays linear with every bump on the
  first-parent chain. Cost: drift, reconcile leaves (each a fix leaf, plan repair, approval,
  developer, reviewer and probe, 30-60 min per the generated-artifacts ADR, section 1), a
  serialized release window, and the dead-bump risk (0.54.1).
- **Verdict.** Kept as the fallback and for shared-integration hives (section 4.4).

### Option B: cut a release at a chosen commit on main (recommended)

Molecules land when ready. The operator names C. `just bump` runs in a release worktree checked
out at C and writes B there. `just release` pushes `B:refs/heads/main` and the tag in one atomic
push. Origin `main` fast-forwards from the previous release to B, while local `main` stays at T.
Once the tag is verified on the remote, B is merged back into local `main` (M) through a
lifecycle verb. When C = T, local `main` simply fast-forwards to B, which is byte-identical to
today's history.

- **Evidence.**
  - The release workflow, `latest`, `stable` and the seed already key on the tag and on
    `refs/heads/main` as pushed, not on local `main`. **[V]**, table 1.3.
  - B's shape (single parent, `RELEASE_FILES` only) does not depend on C being the tip.
    **[V]**, `release_transaction.py:375-390`.
  - The pre-push hook gates the sha pushed to `refs/heads/main`, so pushing `B:main` gates B.
    **[V]**, `main-push-gate.sh:77`.
  - The release-exact proof binds a commit and its tree, computed from local git at dispatch
    (RX R1). The run is dispatched with `sha` set to the commit (RX.3), not with a branch.
    **[V]** Only the tip clauses tie it to `main`'s tip.
- **Impact.** Holds for scope go away. A release no longer serializes landings: they continue
  on T during the release window, and only their *remote* validations wait for the release
  lane. **[V]** for the lane rule. Origin `main` still equals the last release, so the
  hold-push flow is unchanged. Abandoning a release deletes the release ref and tag; `main` was
  never touched, so no 0.54.1-style dead bump is left behind. **[I]** Cost: a trust-ADR
  amendment, changes to the bump, release, recover and push-gate code, and one merge bubble
  per release when T ≠ C. Bump commits leave the first-parent chain and are reached through
  M's second parent.
- **Rejected sub-variants.**
  - *Tag C itself, with no bump commit.* The tagged tree must carry the version
    (`release.yml:91-99`). **[V]**
  - *Revert unwanted landings on `main` before the bump.* It churns every open container and
    needs a re-revert after the release. **[I]**

### Option C: a release branch cut from main, with cherry-picks and fixes

A `release/X.Y` branch is cut at C and carries B. Fixes are cherry-picked onto it, and later
patch releases are tagged on it.

- **Evidence.**
  - Every tag must descend from `latest` and `stable` (table 1.3). A tag on a branch that
    `main` never merges back breaks the next `main` release's `latest` move, after `publish`
    has already uploaded to PyPI. **[V]** for the order: `latest` needs `publish`, RELEASE-BUMP
    "What the tag builds".
  - So the branch must be merged back after every tag, and each cherry-pick then meets its
    original on `main`. **[I]**
  - Fix beads would land on a second integration branch. RX R5 and the validator rule ("its
    commit reachable from the local integration branch", RX R3) assume one integration branch.
    **[V]** for the text.
- **Impact.** The most flexible option and the heaviest: a second landing target for
  `bh work`, a second validation and trust surface, and duplicate-commit merges. Nothing on
  2026-12-20/21 needed a fix released without the work landed before it. **[I]**
- **Verdict.** Not recommended as the default.

### Option D: hybrid, land always, cut at commit by default, release branch only for hotfixes

Option B for every release. Option C's branch only for a hotfix: when T has landed work that
must not ship and a fix must ship now. The branch starts at the last tag, takes the fix and a
bump, is tagged, and is merged back into `main` before the next cut.

- **Evidence.** B's evidence, plus: holds do not serve the hotfix case either, because once
  unwanted work has landed, a hold cannot remove it. **[I]**
- **Impact.** B's impact. The hotfix path is rare and can be added later without changing B.
- **Verdict.** The target shape. Build B now. Document the hotfix branch as a later option, to
  be built only when it is first needed.

### Comparison

| | A hold | B cut at C | C release branch | D hybrid |
|---|---|---|---|---|
| Molecules land when ready | no | yes | yes | yes |
| Landings continue during a release | no | yes | yes | yes |
| Trust ADR change | none | R1 / RX.6 tip clauses | R1, R3, R5 | as B |
| History | linear, bumps on first parent | one bubble per release when T ≠ C | release branch + back-merges | as B; branch only for hotfixes |
| Abandoned release | dead bump on `main` | delete ref + tag | delete ref + tag | as B |
| Hotfix without unwanted work | impossible | impossible | yes | yes (later) |
| Shared-integration hives | today's flow | out of scope (A) | unclear | out of scope (A) |

## 4. The cross-cutting questions

### 4.1 Release-exact proof, and what "attested green" means when main is ahead

- **B's proof is unchanged in kind.** The tag names B. B's `release-exact` run binds B's
  commit and tree. B's local keys run on B. A local red outvotes a remote green (RX R4). R2 (no
  reuse across columns) stands. **[V]** for the rules.
- **R becomes C.** RX R1's "R is the local integration branch's tip" becomes "R is the cut C
  named by the release transaction: on the integration branch's first-parent chain, descending
  from the last release tag, and B's only parent". The tip clause in `_release_candidate`,
  `scripts/release_attest_remote.py` (documented as proving "the integration branch's tip")
  and `release.preflight_defers_to_push`'s condition change to the same predicate. **[V]** for
  the current sites.
- **The release push's tip check becomes "the tag names the sha pushed to `refs/heads/main`"**
  (`_release_push_target`, and the hook's re-check in `release_push_gate.py hook`). That keeps
  the property RX.6 relies on: the proven commit is exactly the one published.
- **A verdict at C may be old.** The local verdicts C's landing wrote are tree-keyed with a
  TTL (attested-green-adr.md, Decision 3, default `P1D`). A cut more than a TTL back therefore
  carries less to B, and more keys run on B or rest on B's remote run. **[I]**, plus **[A]** for
  the fleet's effective TTL.
- **"Attested green" for T is a separate claim and is untouched.** A release proves B only.
  `bh release preview` and `await` must name B (and C) and must not say "main's tip" when
  T ≠ C. Tree-keying means a release never borrows T's verdicts, and T never borrows B's
  (B's tree is unique: C plus the release files). **[I]**

### 4.2 Bump-commit placement, and how main continues past it

- Proposed: B lives on the release ref at C, never on T.
- **C = T:** local `main` fast-forwards to B, as today.
- **C ≠ T:** M = `chore(merge): release vX.Y.Z` lands B into local `main` through the merge
  slot (like any landing), **after** the tag is verified on the remote. Before then, recover
  only deletes the release ref and the tag and never rewrites `main`. That is an improvement on
  today, where recover resets local `main` (attested-green-adr.md, "Release orchestration").
- M can only conflict on `RELEASE_FILES` that changed on `main` after C. In practice that means
  `uv.lock`, `Cargo.lock` or `pyproject.toml` from a dependency change. CHANGELOG.md has only
  the bump's own section. RELEASE-BUMP.md treats any other changelog edit as a real doc change.
  **[I]**
- **The next cut must descend from the last tag** (so, after M). This is checked at the bump.
  The atomic push would reject a non-fast-forward of origin `main` anyway, before anything is
  published. **[I]** from `push-main.sh` (`--atomic`, never forced).
- **[A]** to check: Commitizen's version and changelog for the next release include the
  commits in C..T. Tags are found by `tag_format`, and `tag..HEAD` excludes only ancestors of
  the tag (`pyproject.toml:330-345`).
- **[A]** to check: nothing scans the first-parent chain for `bump:` commits.

### 4.3 The release lane (`bh-ecvn5w` / `bh-7yqvzp`) and how the run checks out the commit

- The lane marker carries the release sha and its owner's pid, and it is held from B's dispatch
  to the release push's end (RELEASE-BUMP.md:166-178). Where B sits does not matter. **[V]**
- The `release-exact` run is dispatched on `main`'s workflow with `sha` set to the commit, over
  a validate ref (RX.3 step 1). It already checks out an exact commit, not a branch. **[V]**
- **New interplay.** With holds gone, finishes land *during* the release window. Their remote
  runs wait at admission while the lane is held (not dropped, not rerouted). Their local gates
  share the slots with the release's local keys. Release gates are `critical-path` on the
  broker's `local` engine, but the default `slots` engine admits first come, first served
  (RELEASE-BUMP.md, "Release gates take priority"). **[V]** On a `slots` host a concurrent
  finish can therefore delay B's local keys. **[I]**

### 4.4 Pushing main past the release commit (push gate, hold-push, tags or branch)

Three ways to publish:

1. **`B:refs/heads/main` plus the tag, atomically (recommended).** Origin `main` = the last
   release, as under hold-push. The hook gates B. Step 2's single-tag skip still applies. The
   seed workflow seeds B's tree, as today. `push-main.sh` needs a source-sha argument, because
   today it pushes the local branch by name. **[V]** for each current behaviour.
2. **T plus the tag.** This publishes unreleased work and runs the `push-main` gate on T, a
   tree no release run proved. It ends the hold-push flow. Not recommended.
3. **The tag alone (plus an optional pushed release branch).** The hook does not gate a push
   that does not update `refs/heads/main` (`main-push-gate.sh:83`). **[V]** This would need a
   new tag gate. Origin `main` would lag the release, so the seed would not match it. Not
   recommended.

**Shared-integration hives** (`work.integration.mode: shared`) keep today's flow. Origin `main`
there already contains C and moves under other frames, so `B:main` is not a fast-forward. RX
R5 already excludes these hives from `release-exact`. **[V]** for R5.

### 4.5 Generated artifacts (`bh-vlre2x`), only where relevant

- B changes `RELEASE_FILES` only, so no guarded generated artifact enters a release commit.
  **[V]** (`release_transaction.py:386-390`)
- At M, `uv.lock` and `Cargo.lock` are generated files. When they conflict, they are
  regenerated with the commands the bump already uses (`scripts/prepare-release-version.sh`,
  `cargo update -p beadhive --offline`), not resolved by hand. That is the same idea as the
  regenerate tier the generated-artifacts amendment specifies for the inventory hash row. A
  lockfile regenerate entry is not in that amendment's scope. **[I]**
- **[A]**: `pyproject.toml:340` says "the modularization closeout hashes pyproject.toml". If a
  committed artifact hashes it, M must run `scripts/check_generated_evidence.py` and regenerate.
- The two efforts are complementary. The generated-artifacts work lowers the cost of each
  reconcile. This ADR shortens the window in which reconciles arise. **[I]**

### 4.6 The container probe (`bh-bqx9k2`) and cycle-time measures (`bh-wu14wx`)

- If M lands through the merge slot, the probe runs after it, like after any landing. Today a
  bump moves `main` without a probe. **[I]**, section 1.3.
- With no holds, containers live shorter lives, and the probe reports drift sooner for those
  still open. **[I]**
- **Measuring the change.** The baseline is 12/30 repairs (40%) with 8 reconciles, and the
  per-molecule integration tails above. After a GO, the same script over the next week of
  molecules shows whether the repair ratio and the integration tail fall. A hold cannot be told
  apart from repair time today, because both sit in `integration_tail` (section 1.1). A "release
  hold" marker would separate them; that is open question 8, not part of this ADR.

## 5. Recommendation

**GO on Option B as the default release mechanism, with Option D's hotfix branch recorded as a
later option and not built.** Reasons:

1. **It removes the cause, not a symptom.** Holds exist only because a release must be `main`'s
   tip (section 1.2). Cutting at C removes that need. The generated-artifacts work lowers the
   price of each reconcile. This removes the long-held containers that produce them.
2. **The trust model keeps its strength.** The published commit is still the one exactly proven
   (B, commit and tree). The change is two tip clauses, replaced by an explicit cut predicate
   plus "the tag names the pushed sha". No remote result enters the local ledger, and no
   verdict crosses columns.
3. **Hold-push and the channels are unchanged.** Origin `main` still equals the last release,
   `latest` and `stable` still only fast-forward, and the seed still seeds the released tree.
4. **The degenerate case is today.** With C = T the history is byte-identical to today's, so the
   change can be rolled out before anyone cuts below the tip.
5. **Abandoning gets safer.** An abandoned release never touches `main`.

## 6. If GO: implementation outline (outline only, no beads)

1. **Trust amendment first.** An amendment to the remote-verdict trust ADR that replaces RX R1's
   tip clause with the cut predicate (section 4.1), and RX.6's tag-names-the-tip check with
   tag-names-the-pushed-sha. Operator acceptance comes before any code reads it.
2. **Cut selection, read-only.** `bh release preview --cut <rev>` (or a script, avoiding a
   wire-catalog change, as `remote-attest` did) lists C's first-parent landings since the last
   tag (molecule ids from `chore(merge):` subjects), the landings after C that stay out, and
   refuses a C that is not on the first-parent chain or does not descend from the last tag.
3. **Bump at C.** `just bump cut=<rev>` provisions a release worktree at C on the release ref and
   runs the unchanged release transaction there. The preflight and the bump gate receive C as R.
   The release lane, the bump gate and B's release-exact run are unchanged.
4. **Release from the release ref.** `just release` verifies the tag is `HEAD` *of the release
   worktree*, runs `prepare` for B, and pushes `B:refs/heads/main` plus the tag atomically
   (`push-main.sh` with a source sha). The hook's step 2 re-check uses the pushed sha.
5. **Back-merge.** After `push-main.sh`'s `ls-remote` verifies the tag, M lands through the merge
   slot (a lifecycle verb). That probes containers and regenerates conflicted lockfiles. A
   conflict in any other release file refuses, and says so. With C = T it is a fast-forward.
6. **Recover.** Before the tag is published: delete the release ref and the local tag, end the
   lane. After: roll forward as today, and run step 5 if M is missing.
7. **Docs and tests.** Update RELEASE-BUMP.md and the attested-green release section. Add
   hermetic tests with fake repos: a cut below the tip, a cut not on the first-parent chain, a
   cut not descending from the last tag, a lockfile conflict at M, a recover before and after
   the tag, and C = T byte-identical to today. Use injected clocks, no network.
8. **Rollout.** These steps run the installed `bh` (`BH_EXEC`), so the scripts must probe for
   the capability, as the justfile does today. Cutting below the tip is opt-in per release (the
   `cut` argument). With no `cut` argument, today's behaviour is the default.
9. **Measure.** Re-run `scripts/molecule_measures.py` over the first week after rollout, against
   the 40% baseline.

## 7. Risks

- **Trust boundary.** A wrong cut predicate could publish a commit no one meant to release.
  Mitigations: the cut must be a first-parent landing that descends from the last tag; the
  preview lists exactly what is in and out; the tag must name the pushed sha.
- **Back-merge forgotten or failed.** The next release's push of origin `main` is then not a
  fast-forward and is rejected before anything is published (atomic push). That is fail-closed,
  but late. The bump-time descent check makes it early.
- **Slot contention.** Landings during a release share local slots with B's local keys on a
  `slots` host (section 4.3).
- **Old cuts carry less.** A cut past the verdict TTL runs more keys on B (section 4.1).
- **History shape.** Bump commits move off the first-parent chain when T ≠ C. Any tool that
  assumes otherwise breaks **[A]**.
- **Installed-binary lag.** Older installed `bh` versions lack the new paths. The capability
  probes must fail closed for `cut`, and stay open for the default.

## 8. Open questions for the operator

**Open: to be answered before implementation.** The nine questions below remain open.

1. **Origin `main` after a cut:** B (recommended, keeps hold-push) or T?
2. **Back-merge timing:** after the tag is verified (recommended) or before the push?
3. **The release ref:** local only (recommended) or pushed? What is it named?
4. **Trust amendment:** accept the cut predicate in place of RX R1's tip clause, as its own
   amendment to the remote-verdict trust ADR?
5. **Shared-integration hives:** keep today's flow (recommended) or design a tag-only path
   with a new tag gate?
6. **Hotfix branch (Option D):** record it as a later option (recommended) or build it with B?
7. **Holds for risk, not scope:** holds remain possible. Should they be discouraged once
   cutting exists?
8. **Measures:** add a "release hold" marker so `scripts/molecule_measures.py` can separate
   holds from integration repair?
9. **Lockfile conflicts at M:** regenerate automatically (recommended) or refuse and file a
   leaf?

## 9. Operator verdict

Accepted 2026-12-22 (operator): GO on B; D's hotfix branch recorded as a later option.

<!-- Record here: GO / NO-GO / GO with changes, the date, the options chosen, and the answers
to section 8. No implementation bead is filed before this section is filled in. -->
