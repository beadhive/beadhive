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
| `bh-izfwlg` `8bf969073` | `root-composition` | pass | red, then green | 30 s `git` timeouts and a 15 s cleanup timeout. Load average 89 to 123 | inferred: overload; same tree green later |
| `bh-izfwlg` `8bf969073` | `stateful` | pass | red (exit 124), then green | Test watchdog timeout. Load average 32 to 231 | inferred: overload; same tree green later |
| `bh-mnmq26` `1eed43e7b` | `stateful` | fail | green | `test_run_store_index::test_two_processes_writing_the_same_key_leave_a_consistent_index`, one discrepancy | **not root-caused**; a two-process race is assumed |

So there are **4 key results on 3 landings where the local run was red and GitHub was green**. None
is a defect that GitHub missed: each is a flaky test or an overloaded host.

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
GitHub and timed out locally three times.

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

Today, for bead landings on a moved `main` since 2026-12-24 (n=29): median 10.7, mean 11.2,
p90 11.9, max 37.4 minutes (the maximum is the overloaded `bh-izfwlg`).

Paired, for the same landing (remote wall + 0.7 against its own local runs):

| Landing keys | n | Local median | Remote median | Median of the differences | Remote slower |
|---|---|---|---|---|---|
| without `rust` | 25 | 9.6 | 8.1 | -1.6 | 2 |
| with `rust` | 8 | 13.6 | 12.9 | -1.9 | 3 |

**How often `main` moves.** Taking each of the 61 GitHub dispatches since 2026-12-24 as a start,
`main` gained a merge commit within 7.7 minutes in 3%, within 9.8 in 5%, and within 12 in 7% (over 311
dispatches since 2026-12-14: 4%, 5%, 9%).

**Replay with retries** (30 bead landings since 2026-12-24; the 38 since 2026-12-14 give the same
within 0.1):

| Tries before the local fallback | Median | Mean | p90 | Fell back | Remote runs per landing |
|---|---|---|---|---|---|
| 1 | 9.3 | 10.7 | 14.6 | 7% | 1.00 |
| 2 | 9.3 | 10.8 | 14.6 | 2% | 1.07 |
| 3 | 9.3 | 10.8 | 14.6 | 0% | 1.09 |
| Today (local, measured) | 10.7 | 11.2 | 11.9 | | |

The median is 1.4 minutes better. **The p90 is 2.7 minutes worse**: remote runs vary more than local
ones on a normal day. A landing on an unmoved `main` reuses the exact-tree verdict today and would
not change.

### 3. How often the fallback would be forced by infrastructure

| Cause | Count |
|---|---|
| Toolchain download failed in setup, before any test (`scripts/install_toolchain.py`) | **4 of 304** runs that were not cancelled (1.3%): `52006559311` (403, 12-26), `50902667275` (connection reset, 12-21), `50738225384` (403, 12-21), `49908419307` (read timeout, 12-16) |
| Dispatch refused by the GitHub API rate limit | 1 of the 38 landing shadows |
| "Not acquired by Runner" | 0 seen |
| Cancelled runs (cause not determined) | 7 of 311 |
| Failed on red tests | 39 of 304 (mostly epic and release candidates, where catching it is the point) |

### 4. The two ADRs

- The trust ADR's `finish` column "is never remote", and Amendment S1B opens only `finish-exact`,
  for "a top-level epic's `bh work finish`". It names "a standalone bead's merge onto `main`" as
  staying in `finish`. **So the ADR needs new wording.**
- "`union` and `postland` are never remote" does **not** need to change. The exact-tree path lands
  the tested commit and skips the `postland` stale arm (S1B 1b.3 step 9). The fallback runs
  `postland` locally, as today.
- S1B's reason to reject opening `finish` for a standalone bead was that its run comes after its
  land. Testing before the land removes that reason.
- The routing ADR's note of 2026-12-14 says a standalone bead's merge onto `main` "passes no
  candidate and stays `finish`". That sentence needs the matching change.

#### Draft wording (not applied)

For `docs/design/remote-verdict-trust-adr.md`:

> ## Amendment SB (proposed) — a single bead's exact-tree merge onto `main`
>
> Amends Amendment S1B: "Terms added" (`finish-exact`), 1b.1 (row 1a), 1b.2 (F1) and 1b.3.
>
> **`finish-exact` holds two operations:** a top-level epic's `bh work finish`, and a standalone
> bead's `bh work merge`, each onto the integration branch on the local land path, when the caller
> validates T_M and will land M itself. M is the `--no-ff` merge of the bead branch onto P, built
> and signed as today's land builds it (message `chore(merge): bead <id>`). A batch's
> `merge --group`, union and `postland` on `main`, `push-main`, `release` and the audited bypass
> stay in `finish`.
>
> **Row 1a** admits phase `merge` as well as `molecule`, when `candidate` is an object id and the
> target is the integration branch. The executor passes `candidate` only on the exact-tree path.
>
> **F1** reads "`request.bead` equals the landing bead or epic". F2-F6 and every section 1 condition
> apply unchanged. F4 holds: a selected key that is not accepted runs locally on T_M before the land.
>
> **Order and retries.** The candidate is built, dispatched and verified without the merge slot.
> Under the slot, `bh` checks that the integration branch is still P and the bead branch still its
> tested tip, re-verifies, and lands M by compare-and-swap. If either moved, it releases the slot and
> builds a new candidate. After `<N>` candidates (configurable; this study suggests 2), or on a
> setup, dispatch or verification failure, it takes today's local land, which passes no candidate
> and runs `postland` as today. A remote **red** is not such a failure: it follows the hive's
> `on_remote_red` policy.
>
> **Opt-in.** Off by default, per hive. With it off, a bead merge passes no candidate.

For `docs/design/validation-routing-adr.md`, in the note of 2026-12-14, "Failure modes" bullet:

> Rows 4 and 5: a batch's merge onto `main` passes no candidate and stays `finish`. A standalone
> bead's merge does the same unless the hive opted in to trust ADR Amendment SB.

Two choices inside this draft are the operator's: whether to reuse `finish-exact` or add a column of
its own (a separate column can run `shadow_at` without touching epics), and whether S1B's shadow bar
(1b.6) applies again to the new operation.

## Verdict — **NO-GO**

**NO-GO against the table as written, on the comparison row only.**

| Step | Result | Numbers |
|---|---|---|
| Comparison | **Not met** | 4 key results on 3 of 36 landing shadows were local red and GitHub green. All are flaky or overload, not missed defects. One GitHub-only red is not root-caused |
| Time | Met (from a replay) | median 9.3 against 10.7 minutes with retries, n=30; p90 worse, 14.6 against 11.9 |
| Trust ADR | Met | amendment drafted above |

The row has no exception for flaky tests, and S1B's own bar (S3) says "a flaky local test still
counts; the flake is fixed, not retried away". This study does not soften it.

The evidence does favour the design on substance: GitHub reproduced both real reds, testing first
would have kept `main` green at `bh-foutnw` and `bh-h6qhet`, the verifier already passes these runs,
and the median landing gets faster.

## Recommendation

Do not build yet. Either of these turns the answer to GO:

1. **Keep the bar and collect more.** Count landing shadows again after `bh-o4hf12` (only 2 pairs
   with that fix exist so far), once there are 20 more, and root-cause the `bh-mnmq26` GitHub red.
   No new runs are needed; landings produce them.
2. **The operator restates the row** as "no local red that reproduces on the same tree or names a
   defect GitHub missed". On today's data that is met, except that `bh-dalalr`'s tree was never
   rerun.

If it is built: off by default for one hive, two tries, reuse the `finish-exact` machinery, and a
setup or dispatch failure falls back to the local land. A retry of the toolchain download
(`scripts/install_toolchain.py`) would remove all 4 setup failures seen.

## Not measured

- **Load from the new path itself.** Nearly all runs had at most one other validate run in flight.
  GitHub's concurrent-job limit for this account was not read. Each run with the two keys starts
  about 11 jobs.
- **Bursts.** The replay keeps historical arrival times, which today's serial slot shaped. Several
  tasks ready at once would invalidate each other more often.
- **Time to build the candidate, run the other selected keys on it and push it.** Assumed equal to
  today's work.
- **A way to cut the worse p90**, for example falling back sooner when a remote run is slow.
- **The 12 stricter GitHub results outside the landing shadows**, and `bh-mnmq26`, were not
  root-caused.
- **Cost:** GitHub minutes were not counted. The shadow already spends one run per landing; retries
  add about 0.07.
- Whether the validator or workflow needs a change for a `merge`-phase candidate. The trust reports
  suggest not; nothing was built or run to show it.
