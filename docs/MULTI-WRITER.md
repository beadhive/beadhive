# Multi-writer hives

A multi-writer hive is a hive where several frames develop at once, with no primary and no
forwarding: each frame claims beads on its own replica, publishes bead state to its own frame ref,
and lands code on the shared integration branch itself. It is opt-in, per hive, and every key is
off by default. This page is the operator guide and the rollout runbook for the `bh` hive. The
design record is the
[2026-12-05 amendment](design/hq-trust-profiles-and-capabilities-adr.md#amendment-2026-12-05-shared-integration-for-open-hives)
to the trust-profiles ADR.

## What opting in means

Two settings together make a hive multi-writer:

1. **`hive.write_policy: open`** ([write policies](HQ.md#write-policies)). A frame that is not the
   hive's writer authors and claims on its own Dolt replica and publishes only to
   `refs/dolt/frame/<id>`. The writer merges those refs.
2. **`work.integration.mode: shared`** ([key reference](CONFIGURATION.md#work-integration-mode)).
   Honoured only under an effective `open` policy; anywhere else it is **inert** (changes no
   decision, and `bh doctor` and `bh hq why <hive>` say so). It lets any eligible frame run
   `bh work submit`, `merge` and `finish`, and lands code by pushing the integration branch
   (`work.integration_branch`, default `main`) with a compare-and-swap.

| Key | Default | Where it is documented |
|---|---|---|
| `hive.write_policy` | the trust profile's value | [HQ.md](HQ.md#write-policies) |
| `work.integration.mode` | `local` | [CONFIGURATION.md](CONFIGURATION.md#work-integration-mode) |
| `work.integration.max_retries` | `3` | [CONFIGURATION.md](CONFIGURATION.md#work-integration-shared-land) |
| `work.integration_branch` | `main` | [WORK.md](WORK.md#configuration) |
| `work.push_remote` | `origin`; `upstream` is refused in shared mode | [WORK.md](WORK.md#configuration) |
| `work.beads.route` | `api` | [CONFIGURATION.md](CONFIGURATION.md#work-beads) |
| `hive.readiness_warning`, `hive.readiness_window` | `on`, 7 days | [CONFIGURATION.md](CONFIGURATION.md) |

`work.beads.route` matters here because `bh work approve` and `bounce` join its cohort: on `cli` or
`api+cli-fallback` they run through `bd`, and on the default `api` they still fail closed without a
running Beads service (`bh host beads`, see [BEADS-SERVICE.md](BEADS-SERVICE.md)). A frame that
reviews needs one of the two.

## The accepted risk

Several frames pushing one branch without a primary can produce:

- textual conflicts, which bounce the bead to its author with the conflicting paths;
- semantic conflicts that merge cleanly and break validation, which the validation run before the
  push catches and bounces (the bounce itself is not reliably recorded off the writer; see
  [known gaps](#known-gaps));
- lost races, which cost a retry (up to `work.integration.max_retries`, then the land stops and
  the bead stays approved and unlanded);
- double claims, where two frames claim one bead on their own replicas before either sees the
  other's claim.

Opting in is the operator's acknowledgement of these. Nothing in the design prevents them. The
gates (validation, the secret scan, the lease on the push) catch what can break `main` before it
lands; the warnings and reports make the rest visible. Every execute or publish command off the
writer prints the readiness warning once, naming the merge risk, and counts the event.

Bead-state merges carry one more accepted risk, pending operator confirmation: the writer's
frame-ref merge combines changes to **different cells** of one bead row silently (for example one
side changes `status` and the other changes `assignee`), listing the bead under `cell_merged`
instead of holding the ref. The same cell changed on both sides is a real conflict and is held.

### Known gaps

These are not fixed yet; do not rely on them:

- Off the writer, two bounces on the shared land are recorded with a raw `set-state`, which a
  frame under `open` may not write, and each leaves the old `review:approved` label in place: the
  merge-conflict bounce (`work_logic.record_merge_conflict`, which still appends its conflict note)
  and the validation-red bounce (`on_red` in `work_merge.py`, whose result is ignored and which
  writes no note). Treat a bounce after a conflict or a red land as unrecorded until the bead's
  review label is checked by hand; the merge output is the only record of a red land.
- Other off-writer `set-state` sites: `bh work submit --group`, the pairing `claim-frame`
  recording, `work_metrics.record_dispatch_failure` (the `dispatch=` cause that `next` and `loop`
  write) and the recovery `resumable` mark in `work_lifecycle`.
- The two-frame end-to-end tests run only under the `integration` attest key
  ([ATTEST-KEYS.md](ATTEST-KEYS.md)), not in the default gate.

## Keeping concurrent beads on separate modules

The risk shrinks when concurrent beads touch different modules. Give every bead a footprint:

- `path:<repo-relative path>` labels, one per file or directory the bead edits;
- `component:<name>` labels for whole components.

At claim time, under an effective `open` policy (the writer included), `bh work claim` maps those
labels to modules through the [module inventory](design/module-inventory-v1.json) and prints a
warning for every other frame's in-progress claim that shares a module: bead id, frame, shared
module ids. A `path:` label is matched to the module that owns the path; a `component:<name>` is
matched to the module with that id, else the first existing id of `modules/<name>`,
`kernel/<name>`, `adapters/<name>`, `integrations/<name>`, `packages/<name>`,
`packages/beadhive-<name>` or `crates/<name>`. The claim warns and never refuses.

The claim also prints one line when it cannot judge: no `path:` or `component:` label, labels that
map to no module, an inventory that is missing, a hive-data refresh that failed, or claims that
cannot be read. A frame that recorded no `claim-frame:` label is shown by assignee and is always
warned about, even if it is this frame's own. So: label every bead, and when a warning names an
overlap, pick another bead or sequence the two.

The warning is printed once per claim and is **not counted** anywhere; see
[reading the numbers](#reading-the-numbers-after-a-week) for how to measure overlap.

## Runbook: enabling it on the bh hive

Every step below is **operator-applied**. A developer, dispatcher or reviewer agent does not run
them; they change the fleet, so they go through the operator's signed config path. Nothing in the
repository applies them.

Preconditions: the factory and xeno-mac both run a release that contains the multi-writer code;
both frames are bound, admitted and eligible; the hive has hash ids (`issue_id_mode` not
`counter`), because off-writer review gates are top-level beads; `origin` accepts pushes of the
integration branch from both frames; and, before step 6, **local `main` equals `origin/main` on
every frame**. The writer's `main` is normally held unpushed until a release, so publish it first
(a release, or `just push`). Once `shared` is on, the first land refuses while local `main` holds
commits `origin` lacks. Its hint for unpublished `chore(merge)` bubbles is to drop them
(`git reset --keep origin/main`); do not follow that hint for lands you meant to hold, because the
bead branches are gone and new claims fork from `origin/main` without them.

1. **Check the starting point (operator-applied).** On each frame run `bh doctor` and
   `bh hq why <hive>`. Record the effective write policy and the writer frame. Confirm
   `bh hive ready -v` is green.
2. **Choose the writer (operator-applied).** One frame stays the writer: it merges frame refs
   and keeps the hive lease. The other frame is a non-writer.
3. **Set the write policy to `open` for the hive (operator-applied).** Set
   `managed_repos[].hive.write_policy: open` on the `bh` hive's entry in the fleet config. Do not
   adopt the `open` trust profile for the fleet instead: it moves every hive to unsigned authority
   and registration-only admission, which contradicts the trusted-plus-forward posture, and the
   rollback below would not undo it. A fleet-layer `open` is honoured only under `trusted`
   authority; otherwise it is refused as a loosening. See
   [Write policies](HQ.md#write-policies). Re-run `bh hq why <hive>` on both frames; the policy
   must read `open`.
4. **Pick the Beads route for review (operator-applied).** Set `managed_repos[].work.beads.route`
   for the hive to `api+cli-fallback` or `cli` unless the hive's `bh host beads` service runs on
   every reviewing frame. The `bh` hive currently has an explicit `api` override.
5. **Confirm the push remote (operator-applied).** `work.push_remote` must be a real remote
   (`origin`), not `upstream`. Both frames must be able to push `work.integration_branch`.
6. **Set the integration mode (operator-applied).** Set
   `managed_repos[].work.integration.mode: shared` for the hive; like step 3, a fleet-layer `shared`
   is honoured only under `trusted` authority. Optionally set `work.integration.max_retries`
   (default `3`). A host-local `host.yaml` can only tighten this, and its
   `work.integration.mode` is host-global: `local` there turns every hive on that host back to
   `local`, not just this one.
7. **Verify on both frames (read-only).** `bh doctor` shows the effective mode under the hive in
   its `# Write policy` section and says `inert` if the policy is not `open`.
   `bh hq why <hive> --capability execute` and `--capability publish` on the non-writer must now
   allow; the `--json` output carries `detail.integration_mode`. `bh hive frames status <hive>`
   shows the frame refs.
8. **Smoke test (operator-applied).** Run one low-risk bead end to end on the non-writer through
   `bh work claim`, `check`, `submit`, review, `merge`. Confirm the readiness warning printed once
   per command, the land pushed `main`, and the writer's `bh hive frames merge <hive>` picked up
   the frame's bead state.
9. **Release flow.** In shared mode `just bump` and `just release` fetch first and refuse if
   `origin/main` has moved past the local tip; see [RELEASE-BUMP.md](RELEASE-BUMP.md). The old
   practice of holding `main` unpushed until a release does not apply to an opted-in hive.

### Rollback (operator-applied)

Before flipping, drain the approved beads: land every approved bead on the frame that developed it.
A human-gate `submit` never pushes the bead branch, so a bead developed on a non-writer cannot be
landed from the writer afterwards.

Then set `work.integration.mode` back to `local` for the hive (or set `local` in the affected
host's `host.yaml`, which tightens every hive on that host). The next command sees it: a
non-writer frame holds `author` and `claim` only, and `submit`, `merge` and `finish` return to the
writer. Config alone does not restore local behaviour: other frames' pushes left each frame's
local integration branch behind `origin`. On every frame, fast-forward it
(`git merge --ff-only origin/<integration_branch>`) before the next land or claim; until then
local mode forks and lands onto the stale branch, a container refresh refuses on divergence and a
later push is not a fast-forward. To leave multi-writer entirely, also return `hive.write_policy`
to the profile's value and run `bh hive frames merge <hive>` on the writer so every frame ref is merged
before the frames are retired. Rollback loses nothing already pushed: a pushed integration tip is
never rewritten.

## Reading the numbers after a week

The readiness window is `hive.readiness_window` (default 7 days). All counts below are per
hive and per host; read them on the host that recorded them.

| What | Where | How to read it |
|---|---|---|
| Merge-risk events | `bh doctor`, `# Write policy`: "N readiness warning(s) in 7d" on each hive, and on the `work.integration.mode` line the shared-only "N merge-risk warning(s) in 7d"; ledger `$BH_HOME/state/write-policy-readiness.jsonl` on each frame | One event per execute or publish command off the writer (and per other non-primary write). It counts even with `hive.readiness_warning: off`. Read it on each frame. |
| Double claims | `bh doctor`, same section: "N double claim(s) in 7d"; ledger `$BH_HOME/state/double-claims.json`; one bead comment naming each claiming frame | Recorded where the writer merges frame refs, so read it on the writer; the doctor line prints only when the count is above 0. One entry per bead and frame set; a re-run of the merge adds nothing. Resolve with `bh hive frames resolve <hive> --frame <id> --bead <bead> --take main\|frame`. |
| Held frame refs | `bh doctor` frame-ref lines; `bh hive frames status <hive>` | A ref held for a conflict or a double claim, with the rows and both sides' values. |
| Overlap | claim output only | The claim-time overlap warning is printed and not counted. To measure it after a week, list the week's claimed beads (`bh work list --status in_progress --json`, and the closed ones from the same window), group them by their `path:` and `component:` labels through the inventory, and count pairs that shared a module and were open at the same time. Beads with no footprint label cannot be counted; their number is itself a measure of how much the warning could not see. |
| Lost races and bounces | the `bh work merge` output; the bead note "... conflict: rebase onto ..." that a merge-conflict bounce appends | Count bounces per week against merged beads. Counting `review=changes-requested` misses off-writer bounces (see [known gaps](#known-gaps)), and a validation-red bounce writes no note, so only the merge output shows it. A lost race and its retry are not ledgered either. |

A healthy week has a low double-claim count, overlap pairs that were warned about and sequenced,
and bounces that name a real textual conflict. A rising double-claim or overlap count is the
signal to label beads more carefully, to narrow the number of concurrent beads, or to roll back.
