# Spike `bh-qiehr2` — a review attestation gate: items per change, a verdict per item at approve

**Bead:** `bh-qiehr2` · **Seat:** `dev/gatek` · **Type:** research-only (no product code)
**Feeds decision on:** `bh-6x6h2x` (rules registry, repo-policy key, review attestation gate and
convention-check port), under spike molecule `bh-n2i3i5`. Sibling spikes: `bh-si8qhh` (registry
schema and repo-policy key, merged) and `bh-mt5boi` (convention-check port).

All paths are relative to this tree (`main` at `37ae810a7` plus the merged `bh-si8qhh`).
Prototypes and raw outputs are in [`artifacts/bh-qiehr2/`](artifacts/bh-qiehr2/). Every claim
carries its evidence level: **[measured]** (run on the factory for this spike, 2026-12-22),
**[read in code]**, **[read in docs]** (a doc, an ADR, a bead or a bead comment), or
**[inferred]**. Times of
day are UTC unless marked PST; "2026-12-21" means the Pacific day, 2026-12-21T08:00Z to
2026-12-22T08:00Z.

## Question

Three questions:

1. **Submit.** Can `bh work submit` compute the judgment items that apply to a change from the
   rules registry and the diff, and attach them to the review gate? Examples: rollout ordering
   planned, matches its governing ADR, evidence labelled, deletion transition handled.
2. **Approve.** Can `bh work approve` refuse until every applicable item has a recorded verdict
   (met; not applicable with a reason; operator waiver), and keep that record? Is there a
   waiver path that the agent cannot clear itself, and what is the actual trust boundary?
3. **Independence.** Should cross-seat review independence move from advise to enforce, given
   the seat-suffix collisions of 2026-12-21 (`rev/x` approving `dev/x`), and with what
   seat-naming rule?

GO on 1 and 2 if a prototype computes the items for the real 2026-12-21 changes, at a load a
reviewer can answer, and if a record validator refuses every incomplete, stale, self-answered
or forged record, with a waiver whose forgery the evidence rules out.

Not asked: the registry schema (`bh-si8qhh` decided it) or the convention-check port
(`bh-mt5boi`). No product code, config or gate changes here.

## Method

- **M1 Code read.** The review path: `packages/beadhive-core/src/beadhive_core/review.py`
  (`ReviewCommands.approve`, `_guard_self_review`, `person_of`, `Gate`),
  `src/beadhive/work_review.py`, `src/beadhive/work.py` (`approve`),
  `src/beadhive/work_logic.py` (`ensure_review_gate`), `src/beadhive/work_submission.py`
  (`impl__open_submit_gate`), `src/beadhive/work_merge.py` (`impl__guard_bead_merge_gates`).
  Seats and identity: `src/beadhive/work_guards.py`, `src/beadhive/claim_authority.py`,
  `src/beadhive/config_work_settings.py` (`dispatch_reviewer_cross_seat`),
  `src/beadhive/modules/config/contracts.py`, `src/beadhive/bd_passthrough_cli.py`. The intake
  outbox's operator approval: `src/beadhive/modules/intake/domain/outbox.py`. Docs:
  `docs/design/roles-rbac-matrix.md` section 3, `docs/HQ.md` (authority modes),
  `docs/design/hq-trust-profiles-and-capabilities-adr.md`.
- **M2 Policy ADRs, read by git revision** (none is on `main`): INV, CFG and TRU at
  `a880ab53e` (container `bh-5og32i`), INT at `9512bd554` (bead `bh-4c60i8`, Proposed). The
  review ADR (`bh-riiyoo`) is not written yet, so its rules appear here as `REV-draft-*`.
- **M3 Live state, read only.** `bh config get` for `work.dispatch` and the HQ keys; file modes
  of `~/.beadhive/config.yaml` and `/etc/beadhive`; `ssh-keygen -lf` fingerprints of the
  pinned operator key and of every key in `~/.ssh`; `ssh-add -l`; the `bees` user's sudo
  rules; the `user.signingkey` of three worktrees; `git log --format=%G?/%GF` on recent
  commits. No secret was printed: keys by fingerprint only, and this doc names none.
- **M4 Gates and beads.** [`self_review_inventory.py`](artifacts/bh-qiehr2/self_review_inventory.py)
  lists every review gate closed on 2026-12-21 by an approval or a bounce, with the submitter,
  the assignee and the resolving seat, and applies today's self-review rule
  ([`results/self-review-inventory.md`](artifacts/bh-qiehr2/results/self-review-inventory.md)).
  The incident beads: `bh-qxzifj.4`, `bh-k4g7z0`, `bh-ecvn5w.5`, `bh-7yqvzp`, `bh-7sfaiq`,
  `bh-atzrge`, `bh-envkyx`, `bh-vzvy5c` (and its review comment), `bh-vlre2x`, `bh-w7agl`.
- **M5 Prototype.** [`attest_proto.py`](artifacts/bh-qiehr2/attest_proto.py) loads the draft
  judgment registry ([`judgment.registry.md`](artifacts/bh-qiehr2/judgment.registry.md)) and
  the four ADRs, computes the applicable items for a change on `bh-si8qhh`'s diff (exact moves
  paired by blob id), validates a record, and signs and verifies waivers with `ssh-keygen -Y`.
  Subcommands: `cases` (the incidents), `plan-paths` (the items an ADR's own named paths would
  carry), `load` (items per merged bead in a window), `selftest` (47 cases, planted keys only).
  `self_review_inventory.py` has its own selftest (5 cases).
  [`make_results.py`](artifacts/bh-qiehr2/make_results.py) regenerates every file in
  [`results/`](artifacts/bh-qiehr2/results/).

## Evidence

### E1 What bh does at submit and approve today

- **Submit** opens one review gate per sha (a `bd` human gate unless the hive configures a
  `gh:` gate) whose description is `Ad-hoc gate blocking <bead>` and `Reason: bh:review <sha>`,
  nothing else (`work_logic.py:1257-1295`, `ensure_review_gate`) [read in code; measured: of the
  53 gates that `bh bd list --all --type gate --include-gates --closed-after
  2026-12-21T08:00:00Z --closed-before 2026-12-22T08:00:00Z` returned (the Pacific day
  2026-12-21), the 30 review gates all have exactly that description and are all human
  gates]. The batch path already passes a longer reason, as long as the sha stays right after
  the marker (`work_logic.py:1263-1264`) [read in code], so a gate can carry an item list
  without a new `bd` feature.
- **Approve** (`review.py:469-488`) reads the bead and its gates, clears a warden or releaser
  gate if that is what is open, refuses a non-human review gate, runs the self-review guard,
  resolves every open review gate as `approved by <actor>`, and clears the `review:` label
  [read in code]. It reads no checklist; nothing records what the reviewer checked.
- **Merge** (`work_merge.py:1189-1206`) refuses only `review=changes-requested` or an open gate
  [read in code]. It does not require an approval: a review gate closed any other way passes.
- **Gates can be closed without approve.** `passthrough.bd_enabled` is `true` on the factory
  [measured], so `bh bd gate resolve <id>` works, and raw `bd` is on `PATH`
  (`~/.local/bin/bd`) [measured]. Either skips every guard in `approve`. The `approve` docstring
  calls the passthrough route "gated" (`work.py:1429-1433`) [read in code], which holds only
  where the passthrough is off.
- **Precedent for a digest-bound approval:** the intake outbox moves a record to `approved`
  only by an operator approval over the record's digest, minting a single-use grant (rule O5,
  `outbox.py:58,1536-1576`) [read in code]. But "operator" there is any actor name that does not
  start with `dev/`, `disp/`, `crew/` or `coord/` (`outbox.py:111,1035-1039`) [read in code]: a
  `rev/` seat or any free-text name qualifies.
- **The record would have a home.** Beads carry JSON metadata (`bd update --set-metadata`,
  `--metadata`) [measured: `bd update --help`], and bh already keeps documents there
  (`intake.source`, `intake.thread`, `intake.outbox`; `adapters/intake/documents.py`) [read in
  code]. Bead history keeps every version (CLAUDE.md, "Bead history is an archive").

### E2 The identity and trust boundary on the factory

Every identity that a review record or an approval could name is agent-writable on the factory.

| What | How it is set | Who can forge it on the factory |
|---|---|---|
| The approving seat | `--as` > `work.identity.name` > `$BH_DEV` > git (`identity.resolve_actor`) [read in code] | any process: a free string |
| The bead's assignee | written by `claim` into the bead [read in code] | any process with `bd` access |
| The claim record | a JSON file in the worktree's git dir; its docstring says "ZERO spoof resistance" (`claim_authority.py:24-35`) [read in code] | any process with file access |
| Git author and signature | agent mode stamps `user.name=<seat>`, but every worktree signs with `/home/bees/.ssh/id_ed25519` [measured: three worktrees] | commits by `dev/adr4` and by the operator's own name carry the same key fingerprint and both verify `G` [measured: `git log %G? %GF` at `9512bd554`] |
| HQ authority and fleet config | the factory runs `hq.default_authority_mode: trusted` [measured]; under `trusted` "anyone with HQ write access ... is effectively admin" (`docs/HQ.md`, authority modes) [read in docs] | any HQ writer, which the factory is |
| The pinned operator public key | `hq.sql.runtime_operator_public_key` in `~/.beadhive/config.yaml`, owned by `bees`, mode 0644 [measured] | the `bees` user, which every agent runs as |
| Root-owned files | `/etc/beadhive/*` is root-owned [measured]; but a sudo rule on the factory weakens root-owned files as a boundary, tracked in escalation `hq-h2ri` (related `bh-1n9mrb`) [measured] | not relied on here: until `hq-h2ri` is closed, treat root-owned files on the factory as agent-reachable [inferred] |

What was not found on the factory: the private half of the **operator key**. The trust-profiles
ADR says "the operator key never moves onto a frame" [read in docs]; on the factory the pinned
operator public key's fingerprint differs from the only key in `~/.ssh`, and no SSH agent is
reachable (`ssh-add -l`: no agent) [measured: `~/.ssh` and the agent only; other paths on the
host were not searched]. This is the one boundary the waiver can rest on, and it holds only as
long as the key stays off the factory.
The operator's mTLS client certificate on the api route (`docs/HQ.md`) is a second off-host
credential; it was not checked here.

### E3 Seat collisions on 2026-12-21

[measured, [`results/self-review-inventory.md`](artifacts/bh-qiehr2/results/self-review-inventory.md)]
30 review gates were closed that day by an approval or a bounce: 24 approvals, 6 bounces
(gates superseded by a resubmit are not counted). Of the 24
approvals, 21 were by a `rev/` seat and 3 by a dispatcher (`disp/jur4jg`, `disp/lc`,
`disp/d1`), with no reviewer named in the resolution.

Today's guard compares the part after the role prefix of the approver with that of the
assignee (`person_of`, `review.py:409-411,570-587`) [read in code]. It sees **5 of the 24
approvals as self-review**:

| Bead | Assignee | Approved by | Notes |
|---|---|---|---|
| `bh-7yqvzp` | `dev/ecvn5w` | `rev/ecvn5w` | introduced the unmarked repo read of `bh-ecvn5w.5` |
| `bh-y6kiac` | `dev/inv` | `rev/inv` | a spike |
| `bh-pragwl` | `dev/mech` | `rev/mech` | a spike |
| `bh-vzvy5c` | `dev/adr` | `rev/adr` | the ADR whose fresh review found 4 must-fixes (E4, row 4) |
| `bh-x66bre` | `dev/d1` | `disp/d1` | the molecule's own dispatcher (`bh-7sfaiq`, assignee `disp/d1`) |

All 5 passed with a warning: the hive sets `work.dispatch.reviewer_cross_seat: advise` and
`review_mode: self` [measured], although the code default is `hard` (`contracts.py:293`,
`config_work_settings.py:411-422`, bh-e5kv) [read in code]. No approval was by the assignee's
exact seat [measured]. The roles matrix says the by-person comparison is intended ("dev/alice
and rev/alice are the same person in two hats", `roles-rbac-matrix.md:144-147`), and that
`advise` is for a collapsed session under a live human's supervision [read in docs]; the same
file's RBAC table still describes the reviewer guard as "advised" (line 174) [read in docs].

The guard has false positives and false negatives:

- **False positive:** `bh-w7agl` (open, GitHub #29): `rev/design-adr` reviewing a fresh
  sub-agent's work as `dev/design-adr` was refused under `hard`, and retrying as
  `rev/adr-review-a` passed at once, "which shows the guard is keyed on the string" [read in
  docs: the bead].
- **False negatives:** the guard compares only the assignee (`review.py:483`), not the
  submitter or the branch's commit authors [read in code]; and any new name passes, so a
  reused context under a new name is invisible [inferred from E2].

So the 2026-12-21 collisions look like naming accidents: a dispatcher derived both seat names
from one slug. The four `rev/x` approvals most likely came from separate reviewer sub-agents
[inferred from the fan-out pattern; not verified per bead, since nothing records the context].
`bh-x66bre` is a real self-review: the molecule's dispatcher approved a leaf of its own molecule
under `review_mode: self` [read in docs: the bead; inferred].

### E4 Outcome table: the 2026-12-21 cases through the item computation

[measured, [`results/cases.md`](artifacts/bh-qiehr2/results/cases.md)] Each case is the
introducing bead's own `chore(merge): bead <id>` bubble against its first parent, through the
draft registry with its detectors (E6). "Machine" items are the deterministic rules in scope,
answered by bh from the verdict ledger (E5); the others are answered by the seat named.

| # | Case (fix bead) | Change reviewed (bead, merge, approver) | Item that would have been required | Who answers | What it would have changed |
|---|---|---|---|---|---|
| 1 | Missing reader floor (`bh-qxzifj.4`) | `bh-k4g7z0`, `261009d46`, `rev/qx`; the detector finds 4 new config keys (`work.gate.stateful_probe` and its 3 children) | **`CFG-1:verdict`** (machine: `tests/test_fleet_reader_guard.py` green at this tree); CFG-6 (per-hive or global), CFG-7 (set only after every reader runs the floor release), CFG-11 (host-local under a fleet prefix) | bh for CFG-1; the change reviewer for CFG-6, 7, 11 | Approve refuses until the floor test has a verdict at the tree. At the time it ran only at finish (bh-si8qhh E3), so the red moves from finish to review [inferred]. CFG-7 makes the reviewer name the floor release, which did not exist [inferred]. CFG-3 does not fire: its scope is the floor file the change forgot |
| 2 | Unmarked repo read (`bh-ecvn5w.5`) | `bh-7yqvzp`, `161b07203`, `rev/ecvn5w` (a handle collision, E3) | **`INV-1:verdict`** (machine: the probe ran the change's own test modules under the enforcing guard at this tree). INV-1 itself adds no judgment item, because it is deterministic by design; the judgment items that do fire are CFG-6, 7 and 11, for 2 new `release.lane` keys | bh for INV-1; the guard refuses `rev/ecvn5w` (A12, E5) | Approve refuses without a probe verdict for the tree; the probe selects `tests/test_release_lane.py` (bh-si8qhh E1) [read in docs]. CFG-11 is met: `release.lane` has its `HOST_PREFIXES` entry (`partition.py:113-114`) [read in code] |
| 3 | Validator release ordering (v0.54.3, `bh-7sfaiq`) | `bh-atzrge`, `58dffe5f7`, `rev/gitprebuilt` (approved 2026-12-20 16:32 PST, that is 2026-12-21T00:32Z, so outside E3's window; released 2026-12-21 PST) | **TRU-3** (lands only after a verifier that accepts it is installed), **TRU-4** (bead notes the digest and the paths it adds), **TRU-6** (the plan has a rollout-ordering section); REV-draft-1 and REV-draft-2 for its trust-ADR amendment; machine TRU-1, TRU-2 | change reviewer (TRU-3, TRU-4); plan reviewer at kickoff (TRU-6); independent reviewer (REV-draft-1); the operator still runs the release (TRU-5, a reminder) | The question "does the installed verifier accept runs of the new validator?" is forced before approve. The answer then was no (`bh-7sfaiq`: the verifier recomputed with the candidate's path set, all 9 keys ran locally, the release took 2441 s) [read in docs: the bead]. Whether a reviewer would have answered correctly is not provable [inferred]. `bh-envkyx` (the leg-seed CLI, 2026-12-21) carries TRU-3 and TRU-4 the same way |
| 4 | ADR overstated numbers (`bh-vzvy5c`, `bh-vlre2x`) | `bh-vzvy5c`, `7db45c30a`, `rev/adr` at 06:20:59Z; the fresh unanchored review was posted at 07:26:55Z: 4 must-fix, 6 should-fix, 1 nit | **REV-draft-1** (one unanchored independent review), **REV-draft-2** (every number carries its evidence level; one reproduced); TRU-6 via `docs/design/**` | an independent reviewer whose handle is not `adr` (REV-draft-1); the change reviewer (REV-draft-2) | REV-draft-1 refuses `rev/adr` (A12) and needs a review written without the author's framing. The overstated numbers (findings 5 and 6) are REV-draft-2's. By the paths the ADR names (`plan-paths`, measured with the detectors off, ADR scope only, since a plan has no diff to run them on), CFG-6, CFG-7, CFG-11 and `CFG-1:verdict` fire on `contracts.py`: must-fix 3 (key rollout). INT-6 fires only when the plan declares the three deletions: must-fix 4. Must-fixes 1 and 2 (the entry shape, fail-closed rules) match no item; only the independent review covers them |
| 5 | Seat-suffix collisions (5 approvals, E3) | `bh-7yqvzp`, `bh-y6kiac`, `bh-pragwl`, `bh-vzvy5c`, `bh-x66bre` | Not an item: the approve guard, plus A12 on every answer in the record | bh (the guard) | With the naming rule (Recommendation R4) the 4 `rev/x` collisions do not arise: each reviewer gets a fresh handle. Under `hard`, `bh-x66bre` is refused: a dispatcher may not approve a leaf of its own molecule under the same handle |

The ADR overstated-numbers case is the one that a path rule alone cannot catch: half its
must-fixes are about what the ADR proposes, not what its diff touches. Two remedies, both
measured on it: run the registry on the paths the plan names, ADR scope only (catches must-fix
3; must-fix 4 when the plan declares deletions), and require an unanchored independent review for
the rest.

### E5 Record format and the approve-refusal rules (prototype)

The prototype's record is one JSON document per bead and submitted tree (the values below are
placeholders). Approve recomputes the item set itself and never trusts the record's list.

```json
{
  "schema": "bh.review-attestation/v1",
  "bead": "bh-k4g7z0",
  "tree": "<tree id of the submitted tip>",
  "registry": "sha256:<digest of the registry loaded from the integration base>",
  "items": {
    "CFG-6": {"verdict": "met", "by": "rev/qx-r1", "at": "<RFC 3339 time>",
              "evidence": "<file:line, or the plan section, that shows the rule is met>"},
    "CFG-11": {"verdict": "na", "by": "rev/qx-r1",
               "reason": "<why the rule does not apply here, 20 characters or more>"},
    "INV-6": {"verdict": "departed", "by": "rev/qx-r1",
              "reason": "<why this change departs from a SHOULD rule>"},
    "CFG-7": {"verdict": "waived", "by": "operator", "reason": "<text the operator signed>",
              "waiver": {"signature": "-----BEGIN SSH SIGNATURE----- ..."}},
    "CFG-1:verdict": {"verdict": "met", "by": "bh",
                      "verdict_ref": "probe:stateful@<tree id>"}
  }
}
```

Approve refuses on any of these (`refusals()` in the prototype; each is a selftest case)
[measured: 47 of 47 selftest cases pass, `results/selftest.md`]:

| Code | Refuses when | Why |
|---|---|---|
| A0-NO-RECORD | items apply and there is no record | the gate's purpose |
| A1-SCHEMA, A2-WRONG-BEAD | the record is not this schema (including `items` that is not a mapping), or names another bead | no copied records |
| A3-STALE-TREE | the record's tree is not the submitted tip's tree | a resubmit invalidates every answer |
| A4-REGISTRY-MOVED | the registry digest differs from the one loaded at approve | the rules changed between submit and approve; the digest covers the item definitions, the answerer kinds and the waiver namespace and principal (a real loader adds the pinned key) |
| A5-MISSING-ITEM, A6-UNKNOWN-ITEM | the record's items differ from the recomputed set | a record cannot drop or invent an item |
| A7-BAD-VERDICT | an answer that is not a mapping, or a verdict outside `met`, `na`, `departed`, `waived` | |
| A8-NO-EVIDENCE | `met` with no evidence text | "checked" is not evidence |
| A9-NO-REASON | `na` or `departed` with a placeholder or a reason under 20 characters | |
| A10-DEPART-MUST | `departed` on a MUST item | the ADR format lets only a SHOULD depart with a reason |
| A11-WRONG-SEAT | the answering seat is not of the item's answerer kind (`rev/`; `rev/` or `plan/` for plan items), or has an empty handle (`rev/` alone) | catches a developer seat answering by mistake; `by` is self-asserted (E2), so it does not stop an agent that writes `rev/` |
| A12-SELF-ANSWER | the answering seat's handle equals an author's: assignee, submitter, or a commit author of base..tip | E3 |
| A13-MACHINE-ONLY | a machine item not attributed to `bh`, not `met`, or whose `verdict_ref` does not end in `@<this tree>`; also any `waived` machine item | bh-0c2k1i.5: a silently skipped probe must not look like a pass. The prototype checks only those two fields, so a made-up `x@<tree>` passes; the real approve re-derives machine items (R2) |
| A14-BAD-WAIVER | `waived` with a placeholder or short reason, no signature, or one that does not verify for this bead, tree, item, registry and reason under the pinned operator key and namespace | E2 |

Plus the existing approve-level rule: the approving seat itself must not share a handle with an
author (today's guard, under `hard`). The prototype's waiver cases: signed by the operator's key
passes; signed by an agent's key, with the reason edited, moved to another item, replayed on
another tree, unsigned, signed over an empty reason, or signed in another namespace all refuse;
an operator-signed waiver on a machine item refuses too [measured, planted keys]. Machine items
are unwaivable by design: a missing verdict is fixed by running the check at the tree, a red one
by changing the tree.

Where the record lives: bead metadata (`review.attestation`), written only through bh verbs,
with a comment event per answer as the audit line (the `CommentEventStates` pattern,
`review.py:265-337`) [read in code; the placement is a proposal]. Metadata is agent-writable
(E2), so the record proves only "a seat claiming to be X answered", except for waivers.

### E6 Item load on real merges, and the detectors that keep it answerable

[measured, [`results/load.md`](artifacts/bh-qiehr2/results/load.md)] Every bead merge in the
window, through the draft registry: 11 ADR items, 3 draft items, and 14 machine items (one per
deterministic rule). The four ADRs hold 35 policies: 14 deterministic, 11 review-attestation
items, 10 reminders [measured: the loader finds the 14 and the 11; read in docs: the four ADRs'
Counts tables give all three numbers].

The ADRs' scopes say where a rule could matter, which is wider than when it does. Three content
detectors narrow an item to changes that have the content its rule is about (`narrow` in the
registry): `config-schema-delta` (the current config schema gains a key or widens an enum) on CFG-6,
CFG-7 and CFG-11; `validator-paths` (the path is in `VALIDATOR_TOOLING_PATHS` at the base, or is the
verdict workflow) on TRU-3; `clock-read-added` (the file gains a module-qualified clock read or
sleep: `time.time`, `time.time_ns`, `time.monotonic[_ns]`, `time.perf_counter[_ns]`,
`time.process_time[_ns]`, `time.sleep`, `asyncio.sleep`, `datetime.now`, `datetime.utcnow`,
`datetime.today`, `date.today`) on INV-6. The detectors' recall was not measured: there is no
labelled set of changes that should have fired, and a bare `monotonic()` after `from time import
monotonic` is not seen.

| Window | Beads | Judgment items per bead, ADR scope only | With detectors | Change-review items per bead (plan items excluded), with detectors | Beads with no judgment item, with detectors | Beads with no change-review item, with detectors |
|---|---|---|---|---|---|---|
| 2026-12-21 | 24 | median 5.5, max 11 | median 3.5, max 11 | median 2.0, max 9 | 7 of 24 | 7 of 24 |
| 2026-12-01 to 2026-12-21 | 492 | median 2.0, max 13 | median 1.0, max 13 | median 1.0, max 11 | 181 of 492 | 204 of 492 |

- Over the 492 beads the detectors cut judgment items from 1,463 to 1,101 (25 %): INV-6 from
  261 beads to 45, TRU-3 from 98 to 40, CFG-7 from 94 to 48, CFG-6 from 74 to 48, CFG-11 from 64
  to 48. The schema detector fires on 48 of the 492 beads [measured]. On 2026-12-21 it fires
  on 8 of the 24. Three beads added keys themselves: `work.gate.stateful_probe` and its 3
  children in `bh-k4g7z0`, `release.lane` and `release.lane_max_hold_seconds` in `bh-7yqvzp`,
  and `work.gate.check_subset` and its 2 children in `bh-xx29pj` [measured; the first two read
  in code: `fleet_reader_guard.py`, `partition.py`]. The other five carry keys in from main
  through an absorb-main merge on their branch: `bh-00n4zk.5`, `bh-00n4zk.6`, `bh-qxzifj.3`,
  `bh-ecvn5w.4`, `bh-jur4jg.3` [measured: `git log --first-parent` over each bubble's second
  parent shows only a `chore(merge): absorb main` commit touching the schema]. So the
  2026-12-21 figures are upper bounds for every bead that absorbed main.
- The largest remaining sources are plan-time items, TRU-6 (245 beads) and INT-4 (141), whose
  ADRs place them at kickoff, so they are answered once per molecule, not per bead; then INV-4
  (145 beads). For 44 of those 145, the only INV-4 paths are the three generated files the
  commit-policy ADR retires; dropping those files gives 1,051 items in total and INV-4 on 101
  beads [measured].
- A reconcile leaf's bubble carries the main-side changes it merged, so reconciles count high
  (`bh-jur4jg.3`: 103 paths, 11 items) [measured]. A real gate should compute items over the
  bead's own commits, not over a refresh merge [inferred].
- Cost: the 492-bead run with detectors took 49 s, about 0.1 s per bead, standard library and
  `git` only [measured]. Submit pays this once.

### E7 Who can answer which item

The answerer follows from the ADR text, not from the item's level [read in docs]:

| Answerer | Items | Source of the assignment |
|---|---|---|
| bh (machine) | the 14 deterministic rules' verdicts | the policy format: a repo-policy test is decided by a machine (INV ADR, "Deterministic versus judgment") |
| change reviewer (`rev/`) | INV-4, INV-6, CFG-3, CFG-6, CFG-7, CFG-11, TRU-3, TRU-4, INT-6, REV-draft-2, RAT-draft-1 | the ADR entries name the reviewer (INV-4: "The reviewer attests that every changed generated file has a matching generator run"); the drafts by analogy |
| plan reviewer (`rev/` or `plan/`) at kickoff | TRU-6, INT-4 | TRU-6: "the plan reviewer attests it at kickoff, and the change reviewer bounces a change in scope whose plan lacks it"; INT-4: before kicking off or dispatching |
| independent reviewer, unanchored | REV-draft-1 | `bh-riiyoo`'s first bullet; `bh-vlre2x`'s fresh review |
| operator only | waivers; the acts behind CFG-7, CFG-9, TRU-5 (publishing, allow-listing) | CFG-9, TRU-5 notes: fleet config and `validator_digests` are the operator's |

## Verdict — **GO**

**GO on all three, with one limit on the waiver's guarantee.**

1. **Submit: GO.** The items are a pure function of the base-tree registry, the ADRs and the
   diff. The prototype computes them for every 2026-12-21 case and for 492 merged beads in about
   0.1 s each [measured]. With three content detectors the load is a median of 1 judgment item
   per bead over 2026-12-01 to 2026-12-21, and of 2 change-review items on 2026-12-21
   [measured]. The gate can carry the list in its reason today (E1).
2. **Approve: GO.** A record validator with 15 refusal codes (A0 to A14) refuses every incomplete,
   stale, self-answered or forged-waiver record in the prototype, and every machine item not
   attributed to bh at this tree (47 of 47 cases) [measured]. It does not prove a machine verdict
   exists: A13 checks only `by` and the `verdict_ref` suffix, so a made-up `x@<tree>` passes, and
   the real approve must re-derive machine items itself (R2). The record fits the bead metadata bh
   already uses (E1, E5). **The waiver an agent cannot clear itself is an operator SSH signature**,
   because the operator key was not found on the factory [measured: `~/.ssh` and the SSH agent]. The
   limit: on the factory nothing else is a boundary. Gates, labels, metadata, seat names, git
   signatures, host config and HQ (under `trusted`) are all writable by the one Unix user every
   agent runs as (E2). So the waiver stops an agent from *clearing an item*. It does not stop an
   agent from *skipping the gate* (raw `bd gate resolve`, a hand merge). Merge and finish must
   therefore re-validate the record, and only a check outside the factory can close the hand-merge
   path.
3. **Independence: GO to enforce**, by restoring `hard` (the code default) on the hive, together
   with a seat-naming rule that makes a shared handle mean a shared context. The rule removes
   the `bh-w7agl` false positive, so it must ship first. Enforcement stops what happened on
   2026-12-21 (5 collisions, E3): names derived from one slug, and a dispatcher approving its
   own molecule. It cannot stop a determined agent, because names are self-asserted (E2).

## Recommendation

### R1 Submit: compute and attach the items

- Load the judgment registry from the **integration base** (the merge-base tree), never from
  the candidate. A change to the registry or to an ADR's Policies section is then judged by the
  rules it is changing, and fires REV-draft-1 (an ADR change) on itself.
- Compute the items over the bead's own commits (base..tip), skipping refresh merges (E6).
- Append `items: <ids> registry: <digest12>` to the gate reason after the sha, so the existing
  marker regex still matches (E1). Print the checklist at submit, and show each item with its
  statement and paths in `bh work review`.
- Keep the three detectors from E6 and add new ones only with a measured load table. Answer
  plan items (TRU-6, INT-4) once at kickoff on the epic, and let every leaf inherit them.
- Plans run the same computation on the paths they name, plus a declared change-type table
  (delete, move, new config key), at plan review (E4, row 4).

### R2 Approve and merge: refuse, then keep the record

- `bh work attest <id> --item <ID> (--met EVIDENCE | --na REASON | --depart REASON) --as rev/<x>`
  writes one answer into `review.attestation` metadata plus a comment event.
- Machine items are not trusted from the record. Approve, merge and finish re-derive each one
  from the attest ledger and the probe's recorded selection at the submitted tree, and refuse
  when that verdict is missing or red; the record's machine entries are a display copy only.
  The prototype's A13 checks only the record's fields, which a made-up `verdict_ref` satisfies.
- `bh work approve` runs A0 to A14 and today's self-approval guard, all before its first write
  (the core already reads everything before mutating, `review.py:445-450`).
- `bh work merge` and `finish` re-run A0 to A14 against the record. This closes the
  `bd gate resolve` bypass at bh's own boundary (E1).
- Behind a new key, `work.review.attestation: off | advise | enforce`, default `off`, per hive.
  The registry applies to itself: the key needs a `KEY_MIN_READER` floor (CFG-1), a per-hive
  scope decision (CFG-6), and is set only after every reader upgrades (CFG-7), so `advise`
  first.

### R3 The waiver path

- `bh work waive <id> --item <ID> --reason R --print-payload` prints the canonical payload
  (`bh-review-waiver/v1`, bead, tree, item, registry digest, reason; see `waiver_payload`). The
  operator signs it where the key lives: `ssh-keygen -Y sign -f <operator key> -n
  bh-review-waiver@v1`. `--signature FILE` records it. Approve verifies it with
  `ssh-keygen -Y verify` against exactly one allowed signer.
- **Pin the signer where an agent cannot rewrite it unseen**: in the integration-base tree (the
  registry's `[waiver]` table), not in host config, which is agent-writable (E2). A change to
  the pin is a trust-file change whose own item can only be waived by a signature from the
  current pin, so the pin moves only along a signed chain.
- **Name the residual risk:** on the factory an agent can still skip the gate by hand, by
  committing to local `main` (E2). Only a check the operator controls outside the factory
  closes that: re-verifying every waiver and record in the pushed range at `push-main`, run by a
  GitHub-side required check or on the operator's Mac. That check must take the signer pin from
  the previously pushed `main` (the range's base) or from a root of trust outside the tree, never
  from the pushed tip: a local `main` commit can rewrite the in-tree pin together with the
  waivers it signs. Whether the factory's GitHub credential can change branch protection was not
  checked; verify it before relying on GitHub.
- A sudo rule on the factory weakens root-owned files as a boundary (E2). It is tracked in
  escalation `hq-h2ri` (related `bh-1n9mrb`), outside this spike; until it closes, no
  root-owned file on the factory counts as a boundary.

### R4 Cross-seat independence: the seat-naming rule, then `hard`

**The rule:** a seat handle (the part after `<role>/`) names exactly one agent context.

- A dispatcher mints a fresh handle for every agent it launches.
- It never gives a second role to an existing context under another prefix.
- A reviewer's handle never equals the handle of any author of the bead: the assignee, the
  submitter, or a commit author of base..tip.
- A suggested convention: `dev/<slug>` for the developer and `rev/<slug>-r<n>` for review round
  `n`. It is unique per round, readable, and never collides.

Under this rule a shared handle means a shared context, so the by-person comparison is exactly
right and `hard` has no false positives.

Then:

1. Put the rule in the dispatcher, developer and reviewer skills and in the dispatch briefs.
2. Widen the guard from the assignee to all three author sources, apply it to every answer in
   the record (A12), and make the refusal say what was compared (`bh-w7agl`).
3. A collapsed dispatcher (`review_mode: self`) may not approve its own leaves under `hard`
   (`bh-x66bre`); it launches a `rev/` agent with a fresh handle.
4. The operator sets the hive's `work.dispatch.reviewer_cross_seat` back to `hard` (it is
   `advise` today, E3), after steps 1 and 2 land. Keep `advise` only for a supervised,
   collapsed session, as the roles matrix says. Close `bh-x9vrg` with the rule as its answer.

Real independence (different keys per seat) remains future work: the claim authority's
anti-spoof tiers are named in `claim_authority.py`, but the spike it cites (`bh-zspz`) does not
exist in the hive [measured: `bd show` finds no such issue].

### R5 Proposed implementation molecule (for `bh-6x6h2x`)

1. The judgment part of the registry loader (shared with `bh-si8qhh` R5 item 1): answerer
   kinds, `narrow` detectors, machine items from deterministic rules, base-tree loading, digest.
2. Submit: items over the bead's own commits; the gate reason; the checklist in submit and
   `bh work review`.
3. `bh work attest`, and machine items re-derived at approve, merge and finish from the
   attest ledger and the probe selection (never read from the record).
4. Approve refusals A0 to A14; merge and finish re-validation; `work.review.attestation` with
   its floor, `advise` before `enforce`.
5. `bh work waive` (payload, signature, base-tree pin with the signed-chain rule) and the
   operator runbook.
6. The seat guard over all author sources with a clear refusal; the naming rule in the skills;
   then the operator's `hard` switch (R4).
7. The review ADR (`bh-riiyoo`) replaces `REV-draft-1`, `REV-draft-2` and `RAT-draft-1` with
   real ids, and states the naming rule as a policy.
8. Separately: the sudo rule tracked in `hq-h2ri` (R3); an off-host re-check at `push-main`
   with the pin anchored at the previously pushed `main` or an out-of-tree root.

Items 1 to 4 do not depend on the convention-check port or on Actual AI.
