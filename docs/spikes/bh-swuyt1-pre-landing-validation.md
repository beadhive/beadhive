# Spike `bh-swuyt1` — should a single task test its merge result on GitHub before it lands?

**Bead:** `bh-swuyt1` · **Seat:** `dev/finchley` · **Type:** research-only (no product code)
**Feeds decision on:** whether to file a build of pre-landing validation for single tasks (off by
default, one hive), and whether to amend the remote-verdict trust ADR.
**Measured:** 2026-12-26. Times are UTC unless marked PT.

## Question

Today a single task that lands on a moved `main` runs `stateful` and `root-composition` on the
factory after the merge. Should it instead test the merge result on GitHub before taking the landing
slot (as a top-level `bh work finish` does), test again if `main` moved, and after a set number of
tries fall back to today's local run?

GO needs all three rows of the bead's table:

| Step | Bar for GO |
|---|---|
| Comparison | every difference explained; no local red that GitHub called green |
| Time | landing not slower than today at the median, with the retries counted |
| Trust ADR | wording ready for the operator, or shown to be unnecessary |

Not asked: whether to remove the fence from the factory, and whether other boundaries should move.

## Method

Read only. No GitHub run, ref, setting or code was created or changed.

- **GitHub runs:** all 311 `validate-dispatch.yml` runs (`gh run list`), 2026-12-15 to 2026-12-26,
  and the job list of each. Per-key outcomes come from the attestations that `bh` had downloaded to
  `<git-common-dir>/bh/validation/route-downloads` (282 runs).
- **Local runs:** the run manifests under `<git-common-dir>/bh/validation/runs`, since 2026-12-14
  (5178 runs). Reports and `gate.log` are under `.bh/validation/runs`.
- **Matching:** the rule of `modules/work/application/shadow_report.py` pairs a remote result with a
  local one by (tree, `cmd_hash`), taking the newest executed local run. This study matches on the
  same two values but looks at **every** executed local run, so a red followed by a green on the
  same tree is not hidden. Carried verdicts are not runs.
- **Landing shadow:** a run whose candidate commit is the `chore(merge): bead <id>` commit on
  `main`'s first-parent history.
- **Time:** run creation to the last job's end. Local time is first start to last finish of the
  `just attest-*` runs with phase `merge` on the merge commit.
- **Retries:** a replay (1000 repetitions, seeded) of the historical bead landings. Each becomes a
  request at its merge time, draws a remote time from the observed ones, and tests again when `main`
  moved during its run. After N tries it draws a local time.

## Evidence

### 1. Comparison

**There are 36 landing shadow runs, fewer than the 50 asked for.** All were used. The first is from
2026-12-23. Of 38 bead landings on `main` since then, one shadow was not sent (`bh-yhopnq`: `gh
workflow run` answered `HTTP 403: API rate limit exceeded`) and one has no result (`bh-6eihwy`,
2026-12-24; cause not determined).

| Key | Pairs | Both green | Both red | GitHub red, local green | GitHub green, local red (at least once) |
|---|---|---|---|---|---|
| `stateful` | 35 | 33 | 0 | 1 | 1 |
| `root-composition` | 36 | 31 | 2 | 0 | 3 |
| `rust` | 8 | 8 | 0 | 0 | 0 |

Every difference on the landing shadows:

| Landing | Key | GitHub | Local | Explanation | Strength |
|---|---|---|---|---|---|
| `bh-dalalr` `985623de8` | `root-composition` | pass | red | `test_validation_recipe_signals`, `OSError: [Errno 22]` from `pidfd_open`. A flaky test, fixed by `bh-o4hf12`. No rerun of this tree | read from the report and the fix |
| `bh-yni5mv.2` `f9a61e275` | `root-composition` | pass | red, then green | The same `pidfd_open` `EINVAL`, in another test of that file | read from the report; same tree green 13 min later |
| `bh-izfwlg` `8bf969073` | `root-composition` | pass | red, then green | 6 failed tests: three `git` subprocess timeouts (30 s once, 10 s twice) and a 15 s cleanup deadline; **not timeouts:** `test_plugin_process_host` (an assertion, no owner found) and `test_validation_recipe_signals` (no readiness line received). Load average 89 to 123 | inferred: overload, less firmly for the last two; same tree green later |
| `bh-izfwlg` `8bf969073` | `stateful` | pass | red (exit 124), then green | Test watchdog timeout. Load average 32 to 231 | inferred: overload; same tree green later |
| `bh-mnmq26` `1eed43e7b` | `stateful` | fail | green | A real product bug, run `51493800562`: two processes creating the run-store index at once could leave a run unindexed (`bh-4a4new`; fixed by `cdddeeec7`, landed as `9b1ff3536`). No record is lost and a lookup repairs the row | known: the bead names this run and test, and reproduced it in 10 of 2,325 rounds |

So there are **4 key results on 3 landings where the local run was red and GitHub was green**. None
is a defect that GitHub missed: each is a flaky test or an overloaded host. In the other direction,
GitHub caught one real, harmless bug that the local run missed (`bh-mnmq26`).

The two known red `main` events:

| Landing | Local | GitHub | Meaning |
|---|---|---|---|
| `bh-foutnw` `a1b40fb86` | red, `test_worktree_inventory_boundaries` outcome matrix | **fail**, the same 3 tests | Testing before landing would have kept `main` green |
| `bh-dalalr` `985623de8` | red, `pidfd` test | pass | A flaky local test. It would not have run |

A third case is like the first: `bh-h6qhet` `26ed28683` was red both locally and on GitHub with the
same test (`test_worktree_capability_compatibility`).

**Supplement: all kinds of run.** 132 `stateful` and `root-composition` results, from 76 runs
(landing, submit, finish, release), have a local run on the same tree: 98 both green, 16 both red,
12 GitHub red or error with local green, and 6 GitHub green with a local red. The 6 are the 4 above
plus 2 that repeat `bh-izfwlg`'s local runs (the release tree was the same). The 12 stricter GitHub
results were listed by failing test (many are one real-clock test on 2026-12-20) but not
root-caused one by one. Outside the landing keys, `integration` on release `c8a9e4e04` passed on
GitHub and timed out locally three times. The review counted 138 pairs where this study has 132.
A recount with the runs to date still gives 132 (136 if abandoned, interrupted and running local
manifests are counted, which are not results); the difference of 6 was not reproduced.

**The verifier already accepts these runs.** 79 trust reports exist for landing shadows. 76 fail
only `dispatch-shape` and `accept-at`, the two checks that follow from the column being `finish`.
The other 3 are the red results. Signature, pins, fence, junit and runner checks all hold for single
bead merge commits.

### 2. Time

Remote wall in minutes, green runs:

| Sample | n | Median | p90 | Max |
|---|---|---|---|---|
| Landing shadows | 33 | 7.6 | 13.2 | 14.8 |
| Exactly `stateful` + `root-composition` | 60 | 7.7 | 11.1 | 13.9 |
| With `rust` too | 31 | 9.8 | 13.8 | 14.8 |
| With `rust` too, since 2026-12-23 | 15 | 11.25 | | |

Quiet and busy hours (all green runs that include both keys):

| PT hours | n | Wall median / p90 (min) | Longest job queue per run, median / p90 (s) |
|---|---|---|---|
| 00-06 | 24 | 7.9 / 12.8 | 4 / 7 |
| 06-12 | 12 | 7.8 / 11.0 | 4 / 4 |
| 12-18 | 41 | 8.6 / 11.7 | 4 / 72 |
| 18-24 | 34 | 9.2 / 12.3 | 4 / 80 |

| Other `validate-dispatch` runs in flight at dispatch | n | Wall median (min) | Queue median / max (s) |
|---|---|---|---|
| 0 | 100 | 8.5 | 4 / 137 |
| 1 | 10 | 8.4 | 3 / 161 |
| 2 or more | 1 | 8.0 | 69 / 69 |

After the run ends, the finish needed 0.7 minutes at the median (p90 1.1, max 1.2; n=84
`finish-exact` runs) to have a verified attestation on disk. The replay adds 0.7 to each wall.

Today, for bead landings on a moved `main` since 2026-12-24 (n=29, all local keys, `rust` in 5):
median 10.7, mean 11.6, p90 13.6, max 37.4 minutes (the maximum is the overloaded `bh-izfwlg`).

Paired, for the same landing (remote wall + 0.7 against its own local runs):

| Landing keys | n | Local median | Remote median | Median of the differences | Remote slower |
|---|---|---|---|---|---|
| without `rust` | 25 | 9.6 | 8.1 | -1.6 | 2 |
| with `rust` | 8 | 13.6 | 12.9 | -1.9 | 3 |

**How often `main` moves.** From a random moment since 2026-12-24, `main` gained a first-parent
commit within 7.7 minutes in 7%, within 9.8 in 9%, and within 12 in 11% (39 commits). Measured from
past GitHub dispatches instead it is lower (3%, 5%, 7%), probably because many were sent while the
serial slot was held; the random-moment figure is the one to plan with.

**Replay with retries** (30 bead landings since 2026-12-24). "Matched" means a landing draws remote
times only from runs with the same heavy keys (`rust` or not) and none that also ran `integration`
(31 with `rust`, 61 without). Minutes, 2 tries:

| Variant | Median | Mean | p90 |
|---|---|---|---|
| **Matched keys** | **8.7** | **9.9** | **13.5** |
| Matched, landing shadows only (8 with `rust`, 25 without) | 8.3 | 9.3 | 13.9 |
| The same, plus 0.5 minutes to dispatch | 8.8 | 9.8 | 14.4 |
| Unmatched: any run with both keys, `integration` included (too pessimistic) | 9.3 | 10.9 | 14.6 |
| Today (local, measured) | 10.7 | 11.6 | 13.6 |

| Tries before the local fallback (matched keys) | Median | p90 | Fell back | Remote runs per landing |
|---|---|---|---|---|
| 1 | 8.7 | 13.5 | 5% | 1.00 |
| 2 | 8.7 | 13.5 | 0.7% | 1.05 |
| 3 | 8.7 | 13.5 | 0% | 1.06 |

**With matched keys the median is 1.9 to 2.4 minutes better and the p90 is about level** (13.5 to
14.4 against 13.6). Three assumptions favour the proposal: landing requests arrive with today's
spacing, only green remote runs are drawn, and building and pushing the candidate is left out (except
in the 0.5-minute row). A landing on an unmoved `main` reuses the exact-tree verdict today and would
not change.

### 3. How often the fallback would be forced by infrastructure

| Cause | Count |
|---|---|
| Toolchain download failed in setup, before any test (`scripts/install_toolchain.py`) | **4 of 304** runs that were not cancelled (1.3%): `52006559311` (403, 12-26), `50902667275` (connection reset, 12-21), `50738225384` (403, 12-21), `49908419307` (read timeout, 12-16) |
| Dispatch refused by the GitHub API rate limit | 1 of the 38 landing shadows |
| "Not acquired by Runner" | 0 seen |
| Cancelled runs (cause not determined) | 7 of 311 |
| Failed on red tests | 39 of 304 (mostly epic and release candidates, where catching it is the point) |

### 4. What the proposal removes: the independent local run

- **57 of the 60 local runs of `stateful` and `root-composition` since 2026-12-24** (to 2026-12-26
  21:25) are the post-merge landing runs that this proposal removes. The other 3 are reruns on bead
  merge commits.
- **Releases 0.54.10 to 0.54.15 ran neither key locally on the release tree.** For 0.54.11, .12, .13
  and .15 the bump's parent tree had a local run, from a landing; for .10 and .14 neither did.
- So almost no independent local run of the two keys would remain before publication, and a later
  disagreement between GitHub and the factory would not be seen. Trust ADR S1B 1b.7 relies on "a
  local gate still precedes publication", and RX.9 (step 2) describes what is left without it: no
  independent run anywhere between submit and publication.

### 5. The two ADRs

- The trust ADR's `finish` column "is never remote", and Amendment S1B opens only `finish-exact`,
  for "a top-level epic's `bh work finish`". It names "a standalone bead's merge onto `main`" as
  staying in `finish`. **So the ADR needs new wording.**
- "`union` and `postland` are never remote" does **not** need to change. The exact-tree path lands
  the tested commit and skips the `postland` stale arm (S1B 1b.3 step 9). Today's path runs
  `postland` locally, as now.
- S1B's reason to reject opening `finish` for a standalone bead was that its run comes after its
  land. Testing before the land removes that reason.

#### Draft wording (not applied)

For `docs/design/remote-verdict-trust-adr.md`:

> ## Amendment SB (proposed) — a single bead's exact-tree merge onto `main`
>
> Additive, as S1B is. Where it and the text above differ, it governs for a bead landing in a hive
> that opted in.
>
> ### Amends
>
> | Where | Sentence | Becomes |
> |---|---|---|
> | "Terms" table, row `finish` | lists "a standalone bead's `merge` onto `main`" | except on the exact-tree path below, which is `finish-exact` |
> | Section 2, "`submit` and `merge` accept; nothing whose target is the integration branch does" | "a standalone bead's is checked by its merge onto `main`, after the `--no-ff` land ... no remote verdict alone ever keeps a tree on `main`" | on the exact-tree path the bead's tree is checked before the land, and for accepted keys a remote verdict alone keeps it on `main` |
> | Section 11, the rows on a non-`finish` phase string and on a standalone bead's merge | "it is `finish`" | the same exception |
> | S1B "Terms added": P, C, M | "when the finish builds its candidate"; "the container tip"; message `chore(merge): molecule <epic>` | for a bead: P when the merge builds it; C is the approved tip of `wt/bead/issue/<id>`; M's message is `chore(merge): bead <id>` |
> | S1B "Terms added": `finish-exact` | "It holds exactly one operation" | two: a top-level epic's finish, and a standalone bead's `bh work merge` |
> | 1b.1 row 1a | "phase is `molecule`" | phase is `molecule` or `merge` |
> | 1b.1, last paragraph | "the finish path passes `candidate`" | the finish path and the bead exact-tree path |
> | 1b.2 F1 | "`request.bead` equals the epic" | the landing epic or bead |
> | 1b.2 F2 | "Each finish dispatches its own run for its own M" | each landing does |
> | 1b.2 F4 | "Every key the `molecule` profile selects for T_M" | for a bead, every key the `merge-main` profile selects |
> | 1b.2 F5 | "The local land path" of a finish | the same conditions for a bead merge |
> | 1b.3 step 1 | the finish's guards (every child closed, container refresh) | the bead merge's guards, the approved-head guard included |
> | 1b.3 step 2 | "merge C with today's land command" | the same for the approved tip. Only a clean merge makes a candidate |
> | 1b.3 step 3 | "`bead` = the epic"; "a second `bh work finish`" | the bead; a second `bh work merge` |
> | 1b.3 step 4 | other keys run locally on T_M | unchanged: they run before the land, and no local run of them follows it |
> | 1b.3 step 6 | "the container tip must still be C" | the bead branch tip. If `main` or the tip moved: build a new candidate, up to `<N>` |
> | 1b.3 step 9 and "The fallback" | "today's local finish"; the finish's bookkeeping | today's `bh work merge`; the bead's bookkeeping |
> | 1b.3 "In `shadow`" | "validates C under the slot, lands, runs `postland`" | today's bead land, whose `postland` run on the merge is the local half of the pair |
> | 1b.4 | "every key whose remote result is red, unknown or advisory" stays local; the finish's conventions checks | for a bead: red as below; unknown or advisory takes today's path; the bead merge's checks |
> | 1b.5 | "only a `molecule` validation that passes a candidate reaches row 1a"; "The finish onto `main` does not use the union tier" | `merge` reaches it too; a bead merge keeps its rebase and union tiers, only on today's path |
> | 1b.6 S2, S5, S8 | counted over top-level finishes | counted over bead landings for this operation (S1, S3, S4, S6, S7 as written) |
> | 1b.7 "A local gate still precedes publication" | "`push-main` and `release` stay local and run every key" | does not hold where `release-exact` accepts a key: see "Residual" below |
> | 1b.8 | "The finish then passes no candidate" | the opt-in set to `off` does the same for bead landings alone |
> | S1B "Failure modes" | push or dispatch failure, run lost, `attest` advisory: "the keys run locally on T_M" | for a bead: today's path |
> | The same table | "Step 2 conflicts": bounce; "A nested epic ..." and hive rows | for a bead, a conflict makes no candidate and takes today's path |
> | "What this amendment does not decide" | "a standalone bead's merge onto `main`" | decided here |
>
> ### Rules for a bead landing
>
> - **Plain merges only.** A candidate is built only from a clean `--no-ff` merge of the approved tip
>   onto P. A conflict, and with it every rebased or union-resolved landing, takes today's path. So
>   do a batch, a `conservative`, `pr`, `loose` or shared-land hive, a re-run of an already landed
>   bead, and an audited bypass.
> - **GitHub unavailable.** If the push or dispatch is refused, setup fails, the run is lost, timed
>   out or cancelled, `attest` answers advisory (at return or at re-verification), or `<N>`
>   candidates went stale, the landing takes **today's path**: no candidate, merge under the slot,
>   `postland` after. It does not run the remote keys on T_M first.
> - **A remote red** is a result, not unavailability. As in S1B the key runs locally on T_M before
>   the land (or the landing stops, under `on_remote_red: fail`). Red: the bead is bounced and
>   nothing lands. Green: M lands after the tip checks, with no local run after. If `main` moved
>   during that run, today's path.
> - **Opt-in.** A per-hive setting with `off` (default), `shadow` and `accept`, separate from
>   `shadow_at` and `accept_at`, because `finish-exact` is already accepted for epics. `<N>` is
>   configurable; this study suggests 2.
>
> ### Residual
>
> The landing runs are almost the only local runs of `stateful` and `root-composition`. With this
> amendment and `release-exact`, a tree can reach a published release with no local run of either,
> and nothing would show GitHub and the factory beginning to disagree. An operator who accepts the
> amendment may also ask for an independent local check.

For `docs/design/validation-routing-adr.md`:

> ### Amends (with trust ADR Amendment SB)
>
> | Where | Sentence | Becomes |
> |---|---|---|
> | D4, row 2 | lists "a standalone bead's `merge` onto `main`" | after row 1a, which takes a candidate |
> | Note of 2026-12-14, `landing_boundary` | "a `molecule` validation with a candidate ...; a candidate with any other phase or target is `finish`" | `molecule` or `merge`; any other |
> | Same note, reachable-column table | "`molecule` reaches `molecule`, `finish-exact` and `finish`" | `merge` also reaches `finish-exact` (D4's table: `merge`, `finish`, `finish-exact`) |
> | Same note, static check | a counting entry at `finish-exact` for every key the `molecule` profile selects | and every key the `merge-main` profile selects; every `local` entry counts, so no passing config fails |
> | Same note, executor | "gains the finish path ... `main` and the container" | and the bead land path, with the bead branch |
> | Same note, "Failure modes", and row 4 of the failure table | a standalone bead's merge onto `main` "passes no candidate and stays `finish`" | unless the hive opted in under Amendment SB |

The runbooks and `docs/VALIDATION-ROUTING.md` that name `finish-exact` would follow with a build.
Two choices are the operator's: reuse `finish-exact` as drafted or add a column, and whether the
shadow bar applies to the new operation as drafted or is waived.

## Verdict — **NO-GO**

**NO-GO against the table as written, on the second half of the comparison row.**

| Step | Result | Numbers |
|---|---|---|
| Comparison | **Not met** | "No local red that GitHub called green" fails: 4 key results on 3 of 36 landing shadows, all flaky or overload, no missed defect. "Every difference explained" is close to met: every landing difference has an explanation (the two `bh-izfwlg` ones inferred); 12 GitHub-only results outside the landing shadows were not root-caused |
| Time | Met (from a replay) | matched keys, 2 tries: median 8.7 against 10.7 minutes, p90 13.5 against 13.6 |
| Trust ADR | **Partly met** | wording drafted above, sentence by sentence; two choices are open and the list has not been re-reviewed |

The row has no exception for flaky tests, and S1B's own bar (S3) says "a flaky local test still
counts; the flake is fixed, not retried away". This study does not soften it.

The evidence does favour the design on speed and on catching defects: GitHub reproduced both real
local reds, caught one bug the local run missed, and testing first would have kept `main` green at
`bh-foutnw` and `bh-h6qhet`. Its cost is the loss of the independent local run (evidence 4).

## Recommendation

Do not build yet.

**First, decide what stays local.** Building this removes almost the only local runs of `stateful`
and `root-composition` (evidence 4). Options to keep an independent check, none decided here: run
today's post-merge keys on a sample of landings (for example every tenth), or run both keys nightly
on the tip of `main`. A sample or a nightly run finds drift late and does not gate the landing.

Then either of these could reopen the question; neither makes it a GO by itself, because the trust
row still needs the operator's two choices and a review:

1. **Keep the bar and collect more.** Count landing shadows again after `bh-o4hf12` (only 2 pairs
   with that fix exist so far), once there are 20 more. No new runs are needed; landings produce
   them. One more local flake would fail the bar again.
2. **The operator restates the row** as "no local red that reproduces on the same tree or names a
   defect GitHub missed". On today's data that is met, except that `bh-dalalr`'s tree was never
   rerun.

If it is built: off by default for one hive, shadow first, two tries, reuse the `finish-exact`
machinery, and today's path when GitHub is unavailable. A retry of the toolchain download
(`scripts/install_toolchain.py`) would remove all 4 setup failures seen.

## Not measured

- **Load from the new path itself.** Nearly all runs had at most one other validate run in flight.
  GitHub's concurrent-job limit for this account was not read. Each run with the two keys starts
  about 11 jobs.
- **Bursts.** The replay keeps historical arrival times, which today's serial slot shaped. Several
  tasks ready at once would invalidate each other more often.
- **Time to build the candidate, run the other selected keys on it and push it.** Assumed equal to
  today's work.
- **Red and slow runs in the replay.** Only green remote runs are drawn.
- **The 12 stricter GitHub results outside the landing shadows** were not root-caused.
- **Cost:** GitHub minutes were not counted. The shadow already spends one run per landing; retries
  add about 0.07.
- Whether the validator or workflow needs a change for a `merge`-phase candidate. The trust reports
  suggest not; nothing was built or run to show it.
