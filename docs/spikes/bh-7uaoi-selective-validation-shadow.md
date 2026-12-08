# Spike `bh-7uaoi` — can one bounded area run a selected subset of the stateful lane safely

**Bead:** `bh-7uaoi` · **Seat:** `dev/speed-4` · **Type:** research-only (no product code)
**Feeds decision on:** `bh-d4px1` (operator go/no-go on selective stateful runs for one bounded
area), under epic `bh-ej102`. `bh-i6gua` and `bh-s9qgm` stay deferred; this spike does not
un-defer them.

## Question

For one bounded area of `src/`, is there a dependency closure and a fail-closed fallback such
that a change confined to that area could run only a selected part of the stateful lane
(`just attest-stateful`) without missing a failure that the full lane catches? And is the saving
large enough to be worth building?

This spike does not change any gate profile, key catalog or selector. It does not ask whether
the full lane can be dropped before main: the full lane stays required before main whatever the
verdict.

## Method

### Sample, fixed before any comparison was run

The number of real changes to shadow was fixed here, and committed, before any selection was
compared with a full-lane result:

- **172 real changes.** Every `chore(merge): bead <id>` or `chore(merge): batch <group>`
  merge reachable from `main` at `f74aeff2` (2026-12-08T04:18Z) and committed on or after
  2026-11-20. For each, the change is `merge-base(P1, P2)..P2`, where `P1` is the merge's first
  parent and `P2` is the landed bead tip.
- **446 stateful-lane run records.** Every run manifest under `.git/bh/validation/runs/` with
  command `just attest-stateful` that started between 2026-11-20T00:00Z and 2026-12-08T07:00Z.
  Each is a complete run of the lane against one tree, with its JUnit report. A run is mapped to
  one of the 172 changes through its `bead` field. Its change is
  `merge-base(run sha, P1)..run sha`, so an earlier red submit is judged on the diff it actually
  ran against. A run that cannot be mapped is counted and reported as unmappable, not dropped.

Every change and every run gets a decision (selected or full lane). Only changes the rule finds
eligible are compared with the full-lane result. The comparison counts a **miss** when a test
failed in the full lane and was not in the selected set. A miss without a fixed cause means
NO-GO.

Disclosure: the list of red runs (bead, failing test ids) was read during the survey that chose
the area, before the sample above was written down. No selection was compared with a result
before this section was committed.

### Shadow procedure

Shadow means: compute what the selection would skip, still run everything, and compare. For the
historical runs, "everything" is the recorded full-lane run. Injected faults (below) get a fresh
full-lane run. Faults live only in a disposable detached worktree under
`/data/bees/beadhive/scratch-builds/disp-speed/bh-7uaoi/` and are never committed.

Runs are made at `-n 4` under the shared validation flock, with `BH_DOLT_SLOTS=12` and
`BH_TEST_TIMEOUT_SECONDS=2400`.
