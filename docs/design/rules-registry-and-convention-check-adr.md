# ADR: One rules registry, a repo-policy key, a review attestation gate and a convention-check port

**Status:** Proposed 2026-12-22, for operator acceptance; revision 3, 2026-12-22. Decision bead
`bh-6x6h2x`, under spike molecule `bh-n2i3i5`. The unanchored independent review (REV-1) ran: the
reviewer seat `rev/ux1` recorded it on `bh-6x6h2x` (REV-8) and found 6 must-fixes, which
revision 2 addresses (sections 3.1, 3.3, 4.2, 5 and 5.2). A scoped re-review by `rev/zq3` found 1
of them partial and 1 new must-fix; revision 3 answers both and three should-fixes, and carries
the rest to implementation (section 11). It remains Proposed and is not accepted.
**Acceptance order:** the five policy ADRs this one consumes are themselves Proposed, so this
ADR is accepted after them or together with them. The registry binds to their entry ids, so an
id that changes during their acceptance is re-read by the replan.
**Evidence:**
[`bh-si8qhh` rules registry and repo-policy key](../spikes/bh-si8qhh-rules-registry.md),
[`bh-qiehr2` review attestation gate](../spikes/bh-qiehr2-review-attestation.md) and
[`bh-mt5boi` convention-check port and Actual AI](../spikes/bh-mt5boi-convention-check-port.md),
all three merged into the `bh-n2i3i5` container.

> The operator's direction of 2026-12-22 (the `bh-n2i3i5` description) is that a checklist must
> be enforced, not remembered: deterministic rules go into the attest-key gates, judgment rules
> are caught at submit or review, reminders come up front, and all three are generated from one
> registry of org and repo conventions. This ADR decides how. It changes no product code, files no
> bead and runs no replan; the implementation molecules are named at a coarse level in
> [section 8](#8-sequencing-and-implementation-molecules-named-not-filed). The bead's acceptance
> files them "on GO" through `/bh:replan bh-n2i3i5`. This ADR reads GO as the operator's
> acceptance of this record, not as the spike verdicts, so nothing is filed before acceptance.
>
> **This is a decision record, not a policy ADR.** It has no level-2 heading that reads exactly
> `Policies`, so a policy loader reads nothing from it. It consumes the five policy ADRs and their
> shared format: [Repo invariants](repo-invariants-policies-adr.md) (INV, which defines the
> format), [Config change](config-change-policies-adr.md) (CFG),
> [Trust, validator and release ordering](trust-validator-release-ordering-policies-adr.md)
> (TRU), [Integration drift](integration-drift-policies-adr.md) (INT) and
> [Review and decision](review-decision-policies-adr.md) (REV). Two rules decided here (the seat
> naming rule and the ratchet rule) are to be written as entries in those ADRs by the
> implementation, not here.

## 1. Context

The retro of 2026-12-21 (the `bh-n2i3i5` description) found 12 of 30 beads across 7 molecules
were integration repairs: 8 reconciles after main moved, and 4 failures seen only in the stateful
check at finish (`bh-jur4jg.4`, `bh-00n4zk.4`, `bh-ecvn5w.5`, `bh-qxzifj.4`). Its root causes:
repo-wide rules enforced only in the heavy `stateful` key that check and submit skip; nothing
telling developers or reviewers which rules apply; approvals of changes that then failed; plans
that missed duties by change type; and a first ADR review that missed 4 must-fixes an unanchored
review found.

Three spikes ran in parallel, each reviewed independently and bounced at least once before merge
(the review comments are on each spike bead). Their verdicts:

| Spike | Question | Verdict | Correction or limit the spike itself records |
|---|---|---|---|
| `bh-si8qhh` | One registry schema; a repo-policy key in the fast profile | **GO** on both | **3 of the 4 finish failures were change-dependent** (a test the change itself added, red under the enforcing guard): no fixed key catches them; the stateful probe's changed-modules half does. Today's probe already selects the failing module of all 4, and the same 13 of 15 replayed inventory beads as the proposed key plus probe: the key's value is structural, not new catches (E1, E2, Verdict) |
| `bh-qiehr2` | Items per change at submit; a verdict per item at approve; cross-seat enforcement | **GO** on all three | **The waiver limit:** an operator SSH signature stops an agent from clearing an item, but on the factory nothing stops an agent from skipping the gate; only a check outside the factory closes that path (Verdict, item 2) |
| `bh-mt5boi` | A convention-check port with a built-in default; Actual AI as its first optional adapter | **The port plus the built-in now; the Actual AI plugin deferred**, not rejected | The plugin's only distinct contribution, the model verdict, was not measured, because a model run needed a host credential the rules forbid touching (M5) |

### Evidence levels

Every factual claim below carries the level the spike doc gave it, in the spike's own words:
**measured**, **read in code**, **read in config** (live hive or fleet config), **read in docs** (a
doc, an ADR or a bead description), **read in beads** (bead state, comments and history),
**read in repo**, **read in the spike artifact(s)** (a prototype or raw output under
`docs/spikes/artifacts/`), **vendor docs** (with "source read, not run" where the vendor source
was read), **observed, not recorded**, **inferred** and **not measured**. A combined label such
as "measured and read in beads" carries both. Each number is
quoted from the spike section named beside it (or, in section 1, from the `bh-n2i3i5`
description, level read in docs) and was not re-measured for this ADR. One count is new here
and is labelled **derived here** (section 5.1): the spike's own inventory rows joined with the
bead store, re-derivable by the reviewer. Revision 2 adds facts the review cited from this tree
(the catalog drift check, the snapshot generator, the justfile's `fast_keys`, the prototype's
merge code, the remote-verdict-trust ADR); each was re-read on this branch and is labelled
**read in code**, **read in docs** or **read in the spike artifact**. A statement this ADR makes
about what to build is labelled **decision**.

## 2. Decision summary

1. **Registry (layers 1 to 3 share it):** one two-layer schema, org and repo, with a
   tighten-only merge defined field by field, keyed by change classes over the impact resolver's
   diff, with git-glob as the one dialect, matched only by the registry (section 3).
2. **Repo-policy key:** a deterministic `repo-policy` attest key in the `check` list and the
   `fast` and `inner` subsets, routed local only, published by the operator at the landing of
   molecule A's last leaf; the stateful probe is **kept and narrowed** to the change-dependent
   half; a one-way ratchet with a 90 s budget (section 4).
3. **Attestation gate:** items computed at submit from the integration-base registry and pinned
   to that digest; a `bh.review-attestation/v1` record in bead metadata; approve refuses on A0 to
   A15; merge and finish re-validate against the submit digest and ask only for a delta of new
   items; machine items re-derived, never read from the record; operator-signed waivers only,
   with the signer pinned in its own waiver file as read from `main`; behind
   `work.review.attestation`, default `off`, `advise` before `enforce` (section 5).
4. **Independence:** the seat-naming rule first, then a guard that compares the approver (and
   every answer in the record) against the assignee, the submitter, the bead's own commit authors
   and **the molecule's dispatcher**, then the operator's switch back to `hard` (section 5.1).
5. **Port:** `conventions` contracts v1 with the built-in `RegistryChecker` as the default and
   only checker; no LLM rubric (section 6).
6. **Actual AI plugin: deferred**, on five measurable reopening conditions and with design-level
   safety requirements stated now (section 7).

Layer 1 (the registry loader, the key and the probe narrowing) does not depend on the attestation
gate, the port or the Actual AI verdict to build or to catch what it catches, so it proceeds
first, as the decision bead's description expects (bh-si8qhh R5; bh-qiehr2 R5; bh-mt5boi R3)
[read in docs]. Two of its guarantees do lean on the gate: a registry entry deleted outright,
and a candidate that drops its own key test, are surfaced only by an attestation item computed
against the base (sections 4.4 and 10). Until molecule D lands, those two stay review-only.

## 3. The registry: schema, layers, change classes and glob dialect

### 3.1 Schema and layers (decision, on bh-si8qhh R1)

Adopt the schema of bh-si8qhh R1, whose prototype loads both draft layers and the ADR Policies
sections, merges them and plans a change from the impact resolver's diff [measured, bh-si8qhh
M6, Verdict].

- **One TOML document per layer**, `layer = "org"` or `"repo"`. The repo layer pins its org
  layer with `extends = {org, file, digest}`; a digest mismatch is an error.
- **Sources:** the repo layer lists ADR files under `[sources].adrs`; each `## Policies` entry's
  id is a rule id. Rules whose ADR does not exist yet use `source = "registry"` with their own
  level, statement and evidence.
- **`[[class]]`:** `id`, `status` (`A`, `M`, `D`, `T`, and a derived `R`), git-glob `paths`, an
  optional `detector`.
- **`[[rule]]`:** `id`, `source`, `on` (class ids), `enforce`, `tests`, `phase`, `deliver`.
- **`enforce` is a set of placements** (decision; the spike's draft has one value): any of
  `reminder`, `attest`, `repo-policy`, `probe`, `precheck`, or an existing key. A single string
  reads as a one-element set. The placements are not interchangeable, so none ranks as a
  substitute for another: `probe` runs only the change's own selected modules and not at `merge`,
  `repo-policy` runs a fixed set on every tree, `precheck` runs a check script, and `attest` asks a
  reviewer.
- **Repo-layer keys:** `[keys.repo-policy]` (the deterministic key, section 4) and `[probe]` (the
  change-dependent half).

**Tighten-only merge, field by field** (decision). The prototype enforces four of these checks
[measured, bh-si8qhh R1]: a lowered tier or level is refused and the org value kept, a dropped org
class path is a finding, an unbound class is a finding, and a `repo-policy` test missing from the
key is a ratchet finding. It leaves four holes the review found [read in the spike artifact:
`registry_proto.py`, `TIER` and `load`]: the three deterministic placements share one tier, so a
repo layer can move a rule from `repo-policy` to `probe`; a repo class replaces the org class's
`status` and `detector`; a repo rule with an org rule's id replaces `on`, `tests` and `phase`
wholesale; and `on = []` raises no finding. The loader merges a repo-layer entry onto the org
entry of the same id as follows, and refuses any other change with a finding, keeping the org
value:

| Entry | Field | Merged value | A repo layer cannot |
|---|---|---|---|
| `[[class]]` | `paths` | union of both layers | drop an org path |
| | `status` | union of both layers | drop an org status |
| | `detector` | the org detector | add or change a detector on an org class (a detector only filters, so it narrows); it may define its own class with one |
| `[[rule]]` | `level` | the higher (`MUST` over `SHOULD`) | lower it |
| | `enforce` | union of both placement sets | remove a placement; moving `repo-policy` to `probe` is a removal |
| | `on` | union of both class lists | empty or shrink it; an empty `on` at any layer, or after the merge, is a finding, never a silent no-op |
| | `tests` | union of both lists | empty or shrink it |
| | `phase` | the earlier phase (`claim` < `check` < `submit` < `review` < `merge` < `finish`) | move a rule to a later phase |
| | `deliver` | union of both audiences | drop an org audience |
| | `source`, `statement`, `evidence` | the ADR entry's, else the org layer's | change them; it may add a `note` |

- **Raising `attest` to a deterministic placement is additive.** A repo layer that adds
  `repo-policy` to an `attest` rule keeps the reviewer item and adds a machine item; it never
  replaces the reviewer's question with a test.
- The ADR entry is a floor too: the merged `enforce` must include the ADR's enforcement, as the
  prototype already checks for a single value [read in the spike artifact: `registry_proto.py`,
  `load`].
- A rule whose class no layer binds is a loader finding, never a silent no-op; every
  `repo-policy` rule's tests must be in the key's `tests`, else a ratchet finding.
- A rule leaves only through a `Withdrawn` entry with a reason (section 4.4), written in the
  layer that owns the rule. A repo layer can never withdraw an org rule, since that is a removal
  the merge refuses; an org rule leaves only by a `Withdrawn` entry in the org layer or in its
  source ADR. Who may write that entry (any seat through review, or the operator only) is an
  operator decision, open question 3 (section 9).

**Where each layer lives** (decision):

- The repo layer is a file at a fixed path in the tree, so it adds no config key and no reader
  floor (bh-si8qhh R5 item 1) [read in code: floors cover new schema keys and widened values
  only, bh-si8qhh E8].
- The waiver signer pin is **not** in the registry file. It lives in its own file,
  `review-waiver.toml`, a sibling of the repo-layer registry file in the same directory; the
  loader molecule fixes both paths together. The spike drafted the pin as the registry's
  `[waiver]` table; the loader refuses that table in the registry file. Only a change to the
  waiver file needs an operator signature; an ordinary registry edit does not (section 5.2).
- The org layer lives at HQ and carries judgment items and reminders only. Anything deterministic
  in it is vendored into the repo layer and pinned by digest, because a tree-keyed verdict must
  depend only on the tree, and the remote runner has no bh config (bh-si8qhh E8) [read in docs].
  The org layer's reference is a config key and needs CFG-1, CFG-7 and CFG-8; it is sequenced
  last (section 8).

### 3.2 Change classes (decision, on bh-si8qhh E4 and R1)

Classes are computed from `GitTreeDiff.changed_paths` (`git diff-tree -r -z --no-renames
--name-status`), which the probe already consumes [read in code, bh-si8qhh E4]. One addition:
exact-move pairing. A `D` and an `A` of the same blob become a derived `R`, only when the blob is
neither the null nor the empty blob and appears exactly once on each side; anything else stays a
plain `D` and `A`, so ambiguity can only make a change look less like a move, never hide a
deletion [measured: `selftest`, 5 cases; the deletion replay of `a0beed435` gives 2 `R` and 10
`D` and fires the deleted-or-moved rules on all 12 files, bh-si8qhh E4].

| Class | Status set and paths (repo layer draft) | First rules on it |
|---|---|---|
| `new-config-key` | `A`, `M`; the config contracts module and the config schema artifacts | CFG-1, CFG-5 (repo-policy); CFG-3, CFG-7 (attest); CFG-8 (reminder) |
| `new-test`, `modified-test` | `A` and `M` on `tests/test_*.py`, `tests/**/test_*.py` | INV-1 (probe) |
| `validator-or-trust-file` | `A`, `M`, `D`, `R`; every `VALIDATOR_TOOLING_PATHS` entry, derived from `validator_paths()`, and the workflows | the validator digest test (repo-policy, after a ratchet); the release-ordering items (attest) |
| `deleted-or-moved` | `D`, `R`; `**` (an org class) | the in-flight scan (attest); the manifest-path check (a new precheck) |
| `wire-or-contract` | `A`, `M`, `D`, `R`; the wire schemas, the contract schemas, the plugin wire version | the wire-release pin (repo-policy, after its import-time read is marked) |
| `product-source` | `A`, `M`; `src/beadhive/*.py` | INV-2 (repo-policy) |

Org classes are generic (`adr`, `deleted-or-moved`, `any-change`). Path-level classes are a
status set plus globs. `new-config-key` stays path-level for the gate, because the floor test does
the schema diff itself; its `detector` only sharpens judgment items [read in code, bh-si8qhh E4].

The spike's `*-draft-*` ids predate the trust, integration and review ADRs, which now exist. The
loader molecule maps them to real ids; `REV-draft-1` is REV-1 and `REV-draft-2` is REV-4, as
bh-mt5boi E3 already reads them.

### 3.3 Glob dialect: git-glob, matched by the registry (decision)

The registry's one dialect is **git-glob** (`**/` spans directories, `*` does not cross `/`),
which is what the policy ADRs already write. The evidence that a choice is forced:

- bh's selectors and the probe manifest use `fnmatch`, where `*` crosses `/` [measured,
  bh-si8qhh E4]. The attest-key selectors match with `fnmatch.fnmatchcase`
  (`adapters/impact_paths.py`) and the probe's policy groups with `fnmatch.fnmatch`
  (`selective_validation.py`) [read in code].
- Over the 5,573 tracked files at `37ae810a7`, `tests/**/*.py` matches 1,131 files as a git glob
  and 195 under `fnmatch`, missing every top-level `tests/test_*.py`; `src/beadhive/*.py` matches
  457 as a git glob and 716 under `fnmatch` [measured, bh-si8qhh E4].
- The vendor CLI's `glob` crate also lets `*` cross `/`, so INV-2's `src/beadhive/*.py` reaches a
  nested contracts module there too [vendor docs; measured on the corpus, bh-mt5boi E2].

So a loader that passed ADR globs to bh's matcher unchanged would silently scope INV-1 out of
most tests. **No translation either.** The spike's R1 says the loader translates git-globs for
bh's `fnmatch` matchers; this ADR departs from that, because the translation cannot be written:
`fnmatch` has no wildcard that stops at `/` (its `*` always crosses it, and `[!/]` matches one
character only), so `src/beadhive/*.py` has no `fnmatch` form that matches the 457 files and not
the 716 [inferred from the E4 counts and the `fnmatch` grammar]. The decision:

- **The registry owns matching.** Its own matcher, with git-glob semantics, is the only one that
  ever sees an ADR or registry glob.
- **Consumers with another dialect get resolved path sets, never patterns.** bh's `fnmatch`
  selectors and the probe's policy groups either call the registry matcher, or receive from the
  loader the exact list of tracked paths a rule's globs select at the evaluated tree (literal
  paths match identically under `fnmatch`, `glob` and git-glob). A vendor adapter gets the same
  resolved list (section 7).
- **Tests:** unit tests pin the two E4 examples, and one compares the registry matcher with
  git's own `:(glob)` pathspec over the tracked files [the oracle is the review's suggestion,
  not run]. The INV ADR's format section is amended to state the dialect (section 8,
  molecule A).

**Format gaps the loader reports**, from parsing all 19 INV and CFG entries [measured, bh-si8qhh
E7]: a test named by file name only ("in that directory") cannot be resolved, so the format will
require one full path per test; and the ADR enforcement field "repo-policy test" conflates a test
module with a runtime hook (INV-1's guard) and a check script (INV-5's), so the registry carries
the placements `repo-policy`, `probe`, `precheck` and an existing key. Both go into the same
format amendment.

## 4. The repo-policy key, the probe and the ratchet

### 4.1 Key content and cost (decision, on bh-si8qhh E5 and R2)

- **Content:** set C of bh-si8qhh E5: today's probe policy groups (`repo-policy`,
  `private-path-policy`, `data-read-guard`) plus `tests/test_config_partition.py` and
  `tests/unit/modules/config/test_schema_artifacts.py`. That is 13 modules and 202 tests,
  generated from the registry's `repo-policy` rules, not hand-listed. The 3 config evidence tests
  stay out, because the evidence precheck already blocks on them [read in docs, bh-si8qhh E5].
- **Cost:** 44.0 s and 43.9 s wall at 4 workers, 60.6 s at 2 workers, of which about 10 s is fixed
  per run (fence, `root-composition-validate`, collection, worker start) [measured, bh-si8qhh E5].
  For scale, the full `stateful` key's median is 477 s in the doc's sample output [read in docs].
- **Recipe:** `attest-repo-policy` runs the stateful lane's marker expression, fence and
  `BH_DATA_READ_GUARD=enforce` at 4 workers, without `--stateful-only`, so marked
  root-composition modules can join later. `stateful-native` ignores the key's modules, so each
  test has one owner, and the key joins the justfile's `fast_keys` in the same change (section
  4.2). Catalog entry in `KEY_RECIPES`, a `DEFAULT_RESERVATIONS` entry like the probe's, a docs
  row, a regenerated catalog snapshot.

### 4.2 Placement and routing (decision, on bh-si8qhh R2 and E8)

- **Phases:** add `repo-policy` to the explicit `check` list and to the `fast` and `inner`
  subsets. It then runs at check, submit, review (reused), merge, and every later phase through
  `inner` and `all`. A submit of the same tree reuses the green check.
- **Local only.** Do not add it to the backend's `accepts.keys`, to `accept_keys` or to
  `fence_exempt_keys`. The router then places it on `factory-local`, and no remote verdict for
  it is accepted [read in config, bh-si8qhh E8]. Remote placement would need an operator fleet
  publish and buys nothing, since a GitHub round trip costs more than the 44 s key [inferred,
  bh-si8qhh E8]. The key must never be fence-exempt: the fence and the enforcing guard are part of
  what it proves.
- **No reader floor:** a new catalog key is a value of an existing list, not a new schema key
  [read in code, bh-si8qhh E8]. It does need rollout order, and the spike's order (land, refresh,
  then publish) does not work. Three facts of this tree force a different one [read in code and
  docs: `scripts/check_attest_catalog.py`, `scripts/generate_attest_catalog_snapshot.py`, the
  justfile's `fast_keys`, `docs/ATTEST-KEYS.md`]:
  - **The drift check is two-way.** `--live-catalog` reports drift both for a live key with no
    recipe and for a recipe with no live key, and drift makes the phase run its legacy command
    and record no key proof. So whichever of "land" and "publish" comes first, every tree on the
    other side of it drifts until the second step.
  - **The committed snapshot is generated from live config.**
    `docs/design/attest-catalog-snapshot-v1.json` is written only by the generator's `--write`,
    which reads the live catalog, and the hermetic checks (`check_native_impact_map.py` in
    `architecture-contracts`, the generator's `--check`) require it to equal the tracked recipes,
    `KEY_RECIPES` and the docs table. A landing commit that adds the recipe without a snapshot
    regenerated after the publish is red.
  - **The legacy command is a key subset.** The fallback `just check-native` runs only the keys in
    `fast_keys` (`docs unit architecture-contracts stateful root-composition packages`). Once
    `stateful-native` ignores the key's modules, a fallback that lacks `repo-policy` in
    `fast_keys` silently skips them.

  **The order** (decision):
  1. **The key leaf is molecule A's last leaf** (decision). It carries, in its landing change, the
     recipe, `KEY_RECIPES`, the reservation, the docs row, the registry file, the
     `stateful-native` ignore list **and** `repo-policy` in `fast_keys`. The ignore list and
     `fast_keys` never land apart.
  2. **The operator publishes** the catalog entry (with the registry's selectors) immediately
     before that leaf's last check, in one publish with the subset and `check` profile change, so
     neither goes out without the other. Fleet and hive catalog publication is operator-only; no
     agent publishes it, and its timing is the operator's (open question 2).
  3. The leaf regenerates the snapshot with `--write` after the publish, in the same landing
     commit, and then checks green and lands on molecule A's container.
  4. Molecule A finishes onto `main` straight after that landing; then in-flight trees refresh
     through assign or claim (CFG-8, INT-2).

  **The drift window lasts until molecule A finishes**, not until the leaf lands: the leaf lands on
  A's container, so `main`, and every tree forked from it, lacks the recipe until A's finish.
  Making the key leaf A's last leaf keeps the window to that leaf's landing plus A's finish. The
  alternative, publishing at A's finish, would need the snapshot regenerated by a commit on the
  container at finish, outside any leaf and its check [inferred], so it is not chosen.

  Between steps 2 and 4, every tree without the recipe (`main` until molecule A finishes, and
  every unrefreshed tree after it) drifts and runs `just check-native`, which still includes
  `stateful` with no ignore list, so it is slow and loud, never silently green [read in config
  and docs; the stale-tree outcome is inferred, bh-si8qhh E8]. The rust key followed the same
  publish-at-landing pattern (`docs/ATTEST-KEYS.md`, `bh-wln2rd`) [read in docs].
- **Side by side:** the key and the narrowed probe run in parallel where the gate engine allows
  it; under the serial `slots` engine check pays the fixed cost twice, about 10 s more [inferred
  from the measurements, bh-si8qhh E5].

### 4.3 The stateful probe: kept, narrowed (decision, on bh-si8qhh R3)

**Kept.** Its selection depends on the base, so it cannot be a tree-keyed key, and it is the only
thing that catches the change-dependent class: 3 of the 4 finish failures and 10 of the 29
inventory beads [measured and read in beads, bh-si8qhh E1, E2]. **Narrowed:** once the key lands,
the `[[policy]]` groups leave `tests/stateful_probe.toml` for the key. **Ordering:** `bh-i3nqe5`
(the probe's silent-pass holes: a missing manifest skips silently, unsafe paths dropped with a
warning, exit 5 green) lands first, because the `bh-0c2k1i.5` miss shows a silently skipped probe
defeats the design [read in code and beads, bh-si8qhh E1, E3]. That dependency is now met:
`bh-i3nqe5` closed and landed on `main` with molecule `bh-pshboe` (`afe25aa67`) on 2026-12-22,
after the spike's measurements and after this branch's base [read in beads].

What the key adds over the probe is structural, not new catches on this inventory
[measured, replay, bh-si8qhh E2 and Verdict]: a tree-keyed verdict reused and carried like any
attest key; a run at `merge`, where the probe does not run; a loud fallback on a stale tree; a
fixed set no missing manifest can skip.

### 4.4 The ratchet rule (decision, on bh-si8qhh R4)

1. **Classify every late red.** A red at any phase after submit (merge, finish, merge-main,
   postland, release, push-main, or a GHA merge-result probe) gets its fix bead labelled
   `ratchet:repo-policy`. The fix classifies the failing test as one of:
   - whole-repo invariant: its module joins the key through a registry rule, in the same fix;
   - change-dependent guard failure: the probe must have selected it, and a miss is a probe bug
     to file, as `bh-v8umvw` was;
   - pinned value or generated evidence: it joins the precheck, or the key within budget;
   - timing or behaviour: not ratcheted (the INV-5 sweep or a normal fix).
2. **Budget:** the key stays at or below 90 s wall at 4 workers on the factory, about twice
   today's 44 s. A ratchet that would exceed it first makes the slowest member cheaper or splits
   it, or records an operator decision. The first such case is `tests/test_bd_cli_boundary.py`,
   one 35.4 s test at 4 workers under load [measured, bh-si8qhh E6], which reached a late phase
   twice in the inventory (`bh-glo8e3.6`, and `bh-semkfu.3` in the provisional recall check) [read in
   beads].
3. **One-way:** a test leaves the key only through a `Withdrawn` rule with a reason. A tree-only
   check cannot see a rule deleted outright, so a deleted registry entry is an attestation item
   computed against the base (section 5) [inferred, bh-si8qhh E8].
   A ratchet fix and a repo-layer `Withdrawn` entry are ordinary registry edits: their items are judgment
   items like any other, and neither needs an operator signature, because the waiver pin is not
   in the registry file (sections 3.1 and 5.2).
4. The rule is written as a policy entry by the attestation molecule (the spike's
   `RAT-draft-1`, which needs a real id in the review ADR, bh-qiehr2 R5 item 7).

Precedent: `bh-n7wvrn` moved a check that ran only inside `stateful` and `root-composition` into
every check after two finish reds [read in beads, bh-si8qhh E2].

**Ratchet debt already known** [measured, bh-si8qhh E6]: `tests/contracts/` (7 modules, 17 tests
with unmarked reads; owned by `bh-13ds2k`, which has since closed and landed on `main` with
`bh-pshboe`, so molecule B re-measures it rather than plans it [read in beads]); the
root-composition registry, which no lane runs
under the guard (287 unmarked tests in 35 modules, 380 s at 4 workers in `report` mode);
`tests/test_plugin_process_host.py`, which errors at collection under the guard until its
import-time read is marked.

## 5. The review attestation gate (decision, on bh-qiehr2 R1 to R3)

**Submit.** Items are a pure function of the registry loaded from the **integration base** (the
merge-base tree, never the candidate), the ADRs and the diff, computed over the bead's own commits
with refresh merges skipped. A change to the registry or to a Policies section is then judged by
the rules it changes, and fires REV-1 on itself. Submit appends `items: <ids> registry:
<digest12>` after the sha in the gate reason, which the existing marker regex tolerates [read in
code, bh-qiehr2 E1], prints the checklist, and `bh work review` shows each item with its statement
and paths. That digest is the **submit pin**: every later boundary judges the record against the
registry it names, never against whatever registry is current (decision; see "Merge and
finish"). Plan items (TRU-6, INT-4) are answered once at kickoff on the epic and inherited by
every leaf. Plans run the same computation on the paths they name plus a declared change-type
table.

**Record.** One `bh.review-attestation/v1` JSON document per bead and submitted tree, in bead
metadata `review.attestation`, written only through bh verbs (`bh work attest <id> --item <ID>
(--met EVIDENCE | --na REASON | --depart REASON) --as rev/<x>`), with a comment event per answer as
the audit line. Fields: `schema`, `bead`, `tree`, `registry` (digest), and `items` keyed by id,
each with `verdict` (`met`, `na`, `departed`, `waived`), `by`, `at`, and `evidence`, `reason`,
`waiver` or `verdict_ref` as the verdict requires (bh-qiehr2 E5).

**Approve refuses** on any of A0 to A15, all checked before its first write (A0 to A14: measured,
47 of 47 prototype selftest cases, bh-qiehr2 E5; A4's meaning and A15 are decisions of revision
2, not in the prototype):

| Code | Refuses when |
|---|---|
| A0-NO-RECORD | items apply and there is no record |
| A1-SCHEMA, A2-WRONG-BEAD | not this schema (including non-mapping `items`), or another bead |
| A3-STALE-TREE | the record's tree is not the submitted tip's |
| A4-REGISTRY-MOVED | the record's registry digest is not the submit pin (the digest the gate reason records, recomputed from the submitted tip's base) |
| A5-MISSING-ITEM, A6-UNKNOWN-ITEM | the record's items differ from the recomputed set |
| A7-BAD-VERDICT | an answer that is not a mapping, or a verdict outside the four |
| A8-NO-EVIDENCE | `met` without evidence text |
| A9-NO-REASON | `na` or `departed` with a placeholder or a reason under 20 characters |
| A10-DEPART-MUST | `departed` on a MUST item |
| A11-WRONG-SEAT | the answering seat is not of the item's answerer kind, or has an empty handle |
| A12-SELF-ANSWER | the answering seat's handle equals an author's (section 5.1 defines the author set) |
| A13-MACHINE-ONLY | a machine item not by `bh`, not `met`, not at this tree, or `waived` |
| A14-BAD-WAIVER | `waived` without a valid operator signature over bead, tree, item, registry and reason |
| A15-SIGNED-ONLY | an operator-only item (a change to the waiver file `review-waiver.toml`, and to that file only, section 5.2) answered by anything but a valid operator signature: `met`, `na` and `departed` are refused from every seat |

Plus the approve-level rule that the approving seat itself passes the guard of section 5.1.
Three corrections the spike's review made are part of the decision:

- **Machine items are re-derived, never read from the record.** The prototype's A13 checks only
  `by` and the `verdict_ref` suffix, so a made-up `x@<tree>` passes [measured, bh-qiehr2 E5].
  Approve, merge and finish re-derive each machine item from the attest ledger and the probe's
  recorded selection at the submitted tree, and refuse when it is missing or red. Machine items
  are unwaivable: a missing verdict is fixed by running the check, a red one by changing the
  tree.
- **A11 is a mistake catcher, not a boundary:** `by` is self-asserted, so it does not stop an
  agent that writes `rev/` [read in code, bh-qiehr2 E2, E5].
- **The registry digest** covers the item definitions, the answerer kinds and the waiver
  namespace and principal (read from the waiver file, section 3.1); the real loader adds the
  pinned key, as read from `main` (section 5.2) (bh-qiehr2 E5, A4). Whether the pin belongs in
  the digest at all is S-b, carried to implementation (section 11).

**Merge and finish** re-run A0 to A15 against the record, pinned to the submit digest (decision).
Re-checking A4 against the registry current at merge or finish would turn every registry or
Policies change on `main`, and every container refresh, into a late red on beads already
approved, which is the class of late failure this ADR exists to remove. So:

- the record is judged against the registry its submit pin names, at the submitted tree, as at
  approve;
- the boundary also loads the registry from its own base (the container at merge, `main` at
  finish) and computes the **delta**: items the newer registry applies to the bead's diff that
  the submit set lacks. Only the delta is asked for, appended to the same record under the newer
  digest and answered with `bh work attest`; no re-submit and no re-approval of the rest;
- an item the newer registry no longer applies stays in the record and stays required: the merge
  is tighten-only in time too, and a rule removed on `main` is a `Withdrawn` entry the reviewer
  sees, not a silent drop;
- under `advise` the delta is reported only; under `enforce` an unanswered delta item refuses the
  land, naming the rule and the digest that introduced it.

Today merge refuses only `review=changes-requested` or an open gate, not a missing approval
[read in code, bh-qiehr2 E1].

**Config key:** `work.review.attestation: off | advise | enforce`, default `off`, per hive. The
registry applies to its own key: a `KEY_MIN_READER` floor (CFG-1), a per-hive scope decision
(CFG-6), set only after every reader upgrades (CFG-7), in-flight trees refreshed first (CFG-8).
So `advise` ships first and `enforce` is a later operator act.

**Reviewer load** [measured, bh-qiehr2 E6]: with three content detectors, a median of 1.0
judgment item per bead over the 492 beads of 2026-12-01 to 2026-12-21, and a median of 2.0
change-review items per bead over the 24 of 2026-12-21; the detectors cut the 492-bead total from
1,463 to 1,101 (25 %). Computing items costs about 0.1 s per bead. Keep the three detectors and add
a new one only with a measured load table. Two carried limits:

- **Detector recall was not measured.** No labelled set of changes that should have fired exists,
  and a bare `monotonic()` after `from time import monotonic` is not seen [not measured,
  bh-qiehr2 E6]. A detector miss drops an item silently, so a narrowed item set is not evidence
  that nothing applies.
- **The 2026-12-21 load figures are upper bounds** for every bead that absorbed main: the schema
  detector fires on 8 of the 24 beads, and 5 of those carry keys in through an absorb-main merge
  [measured, bh-qiehr2 E6]. Reconcile bubbles count high for the same reason.

### 5.1 Cross-seat independence: the naming rule, the guard, then `hard`

**The seat-naming rule** (decision, on bh-qiehr2 R4; it extends REV-3): a seat handle, the part
after `<role>/`, names exactly one agent context.

- A dispatcher mints a fresh handle for every agent it launches, and never gives a second role to
  an existing context under another prefix.
- No handle derived from the dispatcher's own handle is given to another agent: the dispatcher of
  `disp/x` never launches a `rev/x` or a `dev/x`.
- A reviewer's handle never equals the handle of any author of the bead or of its molecule's
  dispatcher.
- Suggested convention: `dev/<slug>` and `rev/<slug>-r<n>` for review round `n`.

Under this rule a shared handle means a shared context, so the by-person comparison of
`person_of` is exactly right and `hard` has no false positives; the rule removes the `bh-w7agl`
false positive, so it ships first (bh-qiehr2 Verdict, item 3).

**The guard's author set** (decision). Today's guard compares the approver with the bead
assignee only [read in code, bh-qiehr2 E3]. It is widened to compare the handle of the approver,
and of every answering seat in the record (A12), against:

1. the bead's assignee;
2. the submitter;
3. the commit authors of the bead's own commits, base..tip, **excluding** commits brought in
   from main by an absorb-main or refresh merge on a reconcile branch (otherwise every main author
   becomes an author of the reconcile; bh-qiehr2 E6 shows reconcile bubbles carry main-side
   changes);
4. **the molecule's dispatcher:** the assignee of the leaf's parent epic and of every ancestor
   epic up to the top-level molecule (the nested case is not measured; it follows from the
   container model).

The refusal names what it compared and which source matched (`bh-w7agl`).

**Why point 4 is needed: the open item from review.** bh-qiehr2 E3 counts 5 of the 24 approvals of
2026-12-21 as self-review under today's rule, and 3 approvals by a dispatcher seat. Today's rule
sees neither a dispatcher approving a leaf of its own molecule nor a `rev/<dispatcher-handle>`
approval, unless the leaf's assignee happens to share that handle. Joining the spike's inventory
rows ([`self-review-inventory.md`][inventory]) with each leaf's parent-epic assignee, read from
the bead store on 2026-12-22 [derived here; not in a spike doc]:

| Leaf | Approved by | Molecule dispatcher (epic assignee) | Seen by today's rule |
|---|---|---|---|
| `bh-jur4jg.3` | `disp/jur4jg` | `disp/jur4jg` (`bh-jur4jg`) | no |
| `bh-jur4jg.4` | `rev/jur4jg` | `disp/jur4jg` (`bh-jur4jg`) | no |
| `bh-00n4zk.4` | `disp/lc` | `disp/lc` (`bh-00n4zk`) | no |
| `bh-00n4zk.5` | `rev/lc` | `disp/lc` (`bh-00n4zk`) | no |
| `bh-00n4zk.6` | `rev/lc` | `disp/lc` (`bh-00n4zk`) | no |
| `bh-k4g7z0` | `rev/qx` | `disp/qx` (`bh-qxzifj`) | no |
| `bh-pxwg1m` | `rev/perf` | `disp/perf` (`bh-0c2k1i`) | no |
| `bh-rn5oyv` | `rev/perf` | `disp/perf` (`bh-0c2k1i`) | no |
| `bh-x66bre` | `disp/d1` | `disp/d1` (`bh-7sfaiq`) | yes (assignee `dev/d1`) |
| `bh-7yqvzp` | `rev/ecvn5w` | `disp/ecvn5w` (`bh-ecvn5w`) | yes (assignee `dev/ecvn5w`) |

So 10 of the 24 approvals were by the molecule's dispatcher seat or by a `rev/` seat carrying the
dispatcher's handle, and 8 of those 10 are invisible to today's rule; with point 4 the guard
would flag 13 of the 24 (the 5 plus these 8) [derived here]. That a shared handle meant a shared
context on 2026-12-21 is **not established**: the spike infers the `rev/x` approvals most likely
came from separate reviewer sub-agents, because nothing records the context [inferred, bh-qiehr2
E3]. The count shows how often the naming accident occurred, not how many self-reviews happened.
Two of the 10 are on the incident chain: `bh-k4g7z0` introduced the missing reader floor of
`bh-qxzifj.4`, and `bh-7yqvzp` the unmarked read of `bh-ecvn5w.5` (bh-qiehr2 E4, rows 1 and 2).

**Then:** a collapsed dispatcher (`review_mode: self`) may not approve its own leaves under
`hard`; it launches a `rev/` agent with a fresh handle, which approves under its own seat instead
of the dispatcher relaying the approval. Once the naming rule is in the skills and briefs and the
widened guard has landed, the operator sets the hive's `work.dispatch.reviewer_cross_seat` back to
`hard`, the code default [measured: the hive sets `advise`; read in code: the default is `hard`,
bh-qiehr2 E3]. `advise` stays for a supervised collapsed session only, as the roles matrix says.
`bh-x9vrg` closes with the rule as its answer.

### 5.2 Waivers and the trust boundary (decision, on bh-qiehr2 E2 and R3)

**The waiver path.** `bh work waive <id> --item <ID> --reason R --print-payload` prints the
canonical payload (`bh-review-waiver/v1`: bead, tree, item, registry digest, reason). The operator
signs it where the operator key lives, in the `bh-review-waiver@v1` namespace, and
`--signature FILE` records it. Approve verifies it against exactly one allowed signer. The signer
is pinned in a tree, in its own waiver file `review-waiver.toml` beside the registry file
(section 3.1; the spike drafted it as the registry's `[waiver]` table), not in host config, which
is agent-writable. The prototype refuses a waiver signed by an agent key, with an edited reason,
moved to another item, replayed on another tree, unsigned, over an empty reason, in another
namespace, or on a machine item [measured, planted keys, bh-qiehr2 E5].

**The pin moves only along a signed chain** (decision; the spike's wording left two gaps the
review found). The spike pins the signer in the integration-base tree and makes a pin change an
item "that can only be waived" by the current pin. But that item is a judgment item, so a seat
that writes `rev/` can answer it `met` instead, and for a leaf the integration base is its
molecule's container, which an earlier leaf of the same molecule can already have changed. So:

- **A pin change is an operator-only item, scoped to the waiver file.** Any change to
  `review-waiver.toml` (status `A`, `M`, `D` or `R`) raises one item whose only accepted answer
  is a valid operator signature over the waiver payload; A15 refuses `met`, `na` and `departed`
  on it from every seat. The item is built into the loader, not a registry rule, so no registry
  edit can drop it. A15 applies to that file only: a change to the registry file (ratchet fixes
  and the registry edits of molecules A, B and D included) raises only its ordinary items and
  needs no operator signature.
- **The current pin is read from `main`, never from a container or the candidate.** On the
  factory, approve, merge and finish verify every waiver, and the pin-change signature, against
  the pin in the tip of `main`. The off-host check reads it from the previously pushed `main`
  (below). A container that changes the pin therefore cannot sign its own later leaves: until the
  change lands on `main`, every waiver in that molecule still verifies against the old pin.
- Local `main` is itself agent-writable by a hand commit (the table below), so on the factory
  this rule stops a pin moved through bh's own verbs, not a hand-merged one; only the off-host
  check, anchored at the last pushed `main`, closes that.

**What is enforceable, and what is not** [measured and read in code and docs, bh-qiehr2 E2]. On
the factory, every identity a record or an approval names is writable by the one Unix user every
agent runs as: the approving seat (a free string), the assignee, the claim record, git author
and signature (the three worktrees checked all sign with one key), HQ under `trusted` authority,
and the pinned operator public key in host config. Root-owned files are not counted as a
boundary either, until the escalation `hq-h2ri` closes. The one boundary found is the operator's
private key, which was not found on the factory (only the agent user's SSH directory and the SSH
agent were searched); that boundary holds only while the key stays off the factory.

| The gate can | The gate cannot |
|---|---|
| refuse an approve whose record is incomplete, stale, self-answered or carries a forged waiver | stop an agent from **skipping the gate**: raw `bd gate resolve` (the passthrough is on and `bd` is on `PATH`), or a hand commit to local `main` |
| make a waiver the one answer an agent cannot produce: it **stops an agent from clearing an item** | prove that a `met` or `na` answer came from an independent seat: `by` is self-asserted, so the record proves only "a seat claiming to be X answered" |
| close the `bd gate resolve` bypass at bh's own boundary, by merge and finish re-validating the record | close the hand-merge path from inside the factory; the off-host check below closes part of it, and made-up judgment answers stay open even there |

**The off-host check (decision: required, separately owned).** Only a check the operator controls
outside the factory can see the hand-merge path: at `push-main` it re-verifies the pushed range,
run as a GitHub-side required check or on the operator's Mac. It takes the signer pin from the
previously pushed `main` (the range's base) or from a root of trust outside the tree, never from
the pushed tip, because a local `main` commit can rewrite the in-tree pin together with the
waivers it signs. Whether the factory's GitHub credential can change branch protection was not
checked [bh-qiehr2 R3]; it is verified before GitHub is relied on.

**What it reads.** The records live in bead metadata, so the check reads the hive's bead store as
pushed to its remote, never the factory's working copy. That store is written by agents, through
bh verbs or raw `bd`, and `by` is self-asserted, so the check can verify what a record says, not
who wrote it. It never reads the factory's attest ledger: a local verdict is same-host filesystem
trust, "any local writer can forge a green", and "local verdicts never travel"
([remote-verdict-trust ADR](remote-verdict-trust-adr.md), sections 3 and 10) [read in docs].
Which read path the off-host runner gets to the bead store is an open question (section 9).

**What it closes, and what it does not** (decision):

| Closed by the off-host check | Not closed |
|---|---|
| **missing records:** a bead merge in the pushed range with items and no record, or a first-parent commit that is neither a bh merge bubble nor operator-signed | **made-up judgment answers:** a `met` or `na` with plausible evidence, written by an agent under any `rev/` handle, passes, because nothing off-host can tell who wrote it |
| **forged or replayed waivers:** each waiver re-verified against the previously pushed pin, for its bead, tree, item, registry and reason | the factory-side gate: it still cannot stop an agent skipping the gate locally; the off-host check only refuses the push |
| **pin rotation outside the signed chain:** a change to the waiver file in the range not signed by the previously pushed pin | machine items it does not re-run: a factory green is not evidence off-host |
| **machine items, only if it re-runs them** (or accepts a signed remote verdict the remote-verdict-trust ADR admits for that key; `repo-policy` is local only, so it is re-run) | |

## 6. The convention-check port and its built-in default (decision, on bh-mt5boi R1 to R3)

**Port: GO.** A new module contract, `beadhive.modules.conventions.contracts`, API version 1,
standard library only, as prototyped in the spike artifact `convention_port.py` (67 selftest
cases, one a sweep of 1,584 adapter runs) [measured, bh-mt5boi M9, R1]:

- **Types:** `Change` (kind `plan` or `diff`, trees, paths with the derived `R`, a
  length-prefixed digest); `Rule` (git-glob paths, statuses, enforcement, source); `RuleSet` with
  the digest that is the record's `registry` field; `Outcome` (`met`, `not_applicable`,
  `conflicting`, `requires_decision`, `not_checked`, the last never green); `CheckerId` with the
  `deterministic`, `uses_model` and `uses_network` flags; `Verdict`; `Report`; `Budget`.
- **Operations:** `describe`, `select` and `brief` (pure, deterministic), `check` (may be slow;
  an adapter may use a model).
- **Rules the types enforce:** `select` and `brief` always come from the built-in, so briefs and
  attestation items never depend on a vendor. A verdict answers an item only when both the
  checker and the rule are deterministic (a machine item, re-derived as section 5 requires);
  everything else is an advisory pre-pass note beside the item, so A5 and A11 are unchanged. An
  adapter's report covers exactly the built-in selection; anything unjudged, unparsed, over budget
  or incoherent is `not_checked`; a plan that declares no paths is `not_checked` on every rule,
  never `not_applicable`.

**The built-in default, `RegistryChecker`**, is the default and the only checker in the first
molecule: `select` and `brief` from the registry's git-glob scopes and change classes plus the
three content detectors; `check` answers a deterministic rule from the verdict ledger at the head
tree, else `not_checked`; an attestation rule is `not_checked` with answerer `rev` (or `plan`); a
reminder surfaces through `brief` at claim. No model and no network; about 0.1 s per bead
[measured, bh-qiehr2 E6]. On the spike's corpus it selects a median of 25.5 rules per bead (max
40), before detectors [measured, bh-mt5boi E9].

**No LLM rubric.** A built-in rubric faces the same unmeasured detection and false-alarm
questions as the adapter, so it waits for the same evidence; the port leaves room for it as one
more advisory checker [bh-mt5boi R2].

**Wiring:** `brief` into `bh work brief` and `claim` (layer 3); `select` into submit's item list
(layer 2). A plugin capability, for example `conventions.checker/v1`, is reserved with the
`CheckerId` flags, so an adapter plugs in later without a contract change. No vendor code ships.

**Two carried review nits that the contract fixes now** (decision):

- **Report notes do not reach the pre-pass.** In the prototype, `prepass_annotations` reads only
  `report.verdicts` [read in the spike artifact]. A non-green verdict an adapter gives on an id
  outside the selection, including an unknown or near-miss id, is correctly dropped, but survives
  only as a `Report` note, so the reviewer never sees it. The pre-pass record therefore carries the
  report's notes (dropped ids, the reason a run was `not_checked`) beside the per-item
  annotations, and `bh work review` shows them.
- **The pre-pass is advisory and never blocks**, so an adapter needs no override path
  (bh-mt5boi E7).

## 7. The Actual AI plugin: deferred (decision, on bh-mt5boi Verdict and R3)

**Provenance (REV-5):** Actual AI (the `actual` CLI, MIT; its Claude Code plugin is Apache-2.0)
was first introduced by the operator in the `bh-5og32i` description and carried into the
`bh-n2i3i5` description (the review ADR records the same, REV-5's own example); nothing here was
tried before `bh-mt5boi` [read in docs and repo; measured: licences, bh-mt5boi E1]. The spike
evaluated 0.25.0, pinned by integrity hash, offline and sandboxed, under planted dummy secrets
only.

**Not rejected:** its bus factor is acceptable (organization-owned; 14 accounts committed to the
CLI in 90 days, 2 make half the commits) [measured, bh-mt5boi E5], and our 43 Policies entries
render to its rule files without moving an ADR, with 0 warnings [measured, bh-mt5boi E2].

**Deferred, for five reasons** [bh-mt5boi Verdict]:

1. **No measured value.** Its selection is our own globs minus change types and with a wider
   `*`; its only distinct contribution, the model verdict, was not measured. On the 4 incident
   changes the needed rule reaches the judge in 4 of 4 [measured]; whether the judge flags it, and
   the false-alarm rate, are **not measured**.
2. **Cost.** A bead-level check sends a median of 170,373 bytes (about 43k tokens) and up to
   1,609,049 bytes (about 400k), in up to 13 runner calls [measured; tokens inferred at 4 bytes
   each]. The vendor's plugin runs a check at the end of every turn [vendor docs]. Model latency
   is not measured; the vendor budgets 150 s per check [vendor docs].
3. **Secrets and egress.** The CLI passes its whole environment to its runner [measured: planted
   values arrived unchanged], can add the parent Claude Code session's sign-in credential to it
   [vendor docs: source read, not run], and an API key in the environment moves the diff to a
   direct HTTPS runner [measured: blocked by the sandbox].
4. **Pinning.** A remote `minimum` dist-tag can refuse a pinned version whatever
   `ACTUAL_NO_UPDATE_CHECK` says, and the plugin self-updates at session start by default [vendor
   docs].
5. **Fit with the gates.** A check that cannot run exits 6 and in hook mode lets the turn through
   (fail-open) [measured; vendor docs]. Non-deterministic verdicts can never be a tree-keyed gate
   or answer an attestation item. Its overrides carry no tree, bead, actor or signature, so they
   are not a trust boundary and never map to a waiver [measured: log keys, bh-mt5boi E7]. Linux
   builds need glibc 2.39, above bh's 2.34 floor [measured, bh-mt5boi E6].

**Reopening conditions.** A follow-up spike may reopen the plugin when all of these hold, each
measured (bh-mt5boi R3 item 2):

- a broker launch exists and was used (the safety requirements below);
- on the four incident changes, the judge returns `conflicting` or `requires_decision` on the
  needed rule in at least 3 of 4;
- on at least 20 clean bead diffs, at most 1 false `conflicting` per 10;
- per-check input is reported per turn, not per bead;
- the version gate is neutralised: no registry egress for the vendor process, or a vendor offline
  mode that also disables the gate.

Two open points the reopening spike must also settle:

- the plan path is unverified: the adapter maps `plan-check` with the exit codes measured for
  `impl-check` (0, 1, 6); only `impl-check` ran [read in the spike artifacts: `convention_port.py`,
  `results/actual-eval.md`];
- the detectors' recall, as for section 5.

**Safety requirements, design level only** (bh-mt5boi E4, R3 item 3):

- The vendor process runs with no network and no credential, with a scrubbed environment, the
  parent-session pointer unset, Claude Code's subprocess scrub on, and in its own pid namespace,
  so no ancestor session's credential is visible to it.
- A `CLAUDE_BINARY` shim forwards only the prompt and schema over a local socket to a broker
  outside the sandbox. The broker grants no tools, does not skip permissions, caps turns and
  budget, and uses a scratch config directory and a dedicated credential. No host secret is
  involved.
- The adapter runs the CLI from bh verbs (`submit`, `review`) and never installs the vendor's
  Claude Code plugin or any harness hook.
- It renders the rules directory per check into a scratch path: one document per policy, with
  the registry's resolved path list for the change in place of globs, since the vendor's `glob`
  crate cannot express a git-glob `*` (section 3.3); SHOULD rules included.
- It pins by integrity hash, records verdicts as advisory pre-pass notes only, and stays off by
  default, enabled per host only where glibc 2.39 is present.

**Regardless of the plugin:** the 68 prose ADRs carry 6 uppercase MUST, SHOULD or SHALL keywords
in total (555 in any case, as prose), so nothing mechanical maps them [measured, bh-mt5boi E2].
Rules that should be checked are written as Policies entries, whatever the checker.

## 8. Sequencing and implementation molecules (named, not filed)

Filed only after acceptance, through `/bh:replan bh-n2i3i5`, linked back to `bh-n2i3i5`. The
names are coarse; the replan decides leaves, sizes and tiers.

| Order | Molecule | Contents | Depends on |
|---|---|---|---|
| 1 | **A. Registry loader and repo-policy key** (layer 1) | repo-layer loader: Policies parsing, the TOML layer, git-glob matching (resolved path sets for `fnmatch` consumers), change classes with exact-move pairing; the registry file with no `[waiver]` table (an ordinary file: its edits need no operator signature); as the molecule's last leaf, the landing leaf with the key's recipe, `KEY_RECIPES`, reservation, docs row, `stateful-native` ignore list, `fast_keys` entry and a snapshot regenerated after the operator's catalog publish, then A's finish (section 4.2 order); the INV format amendment (full test paths, placements, dialect) | none |
| 1 | **C. Seat independence** | the naming rule in the dispatcher, developer and reviewer skills and briefs; the widened guard (section 5.1, all four author sources) with a clear refusal; the REV-3 amendment; then the operator's `hard` switch | none; the naming rule ships before the guard |
| 2 | **B. Probe narrowing and ratchet** | remove the `[[policy]]` groups; the `ratchet:repo-policy` label and checklist (ratchet fixes are ordinary registry edits, no operator signature); ratchet debt (mark `tests/test_plugin_process_host.py`; re-measure `tests/contracts/` after `bh-13ds2k`; a plan for the guard on the root-composition lane) | A; `bh-i3nqe5` (landed) |
| 2 | **E. Convention-check port and built-in** | the contracts module, `RegistryChecker`, `brief` at brief and claim, the reserved capability, report notes in the pre-pass | A (loader) |
| 3 | **D. Review attestation gate** | the judgment part of the loader (answerer kinds, detectors, machine items, base-tree loading, digest); submit items and checklist; `bh work attest`; machine re-derivation at approve, merge and finish; A0 to A15, pinned to the submit digest, with the delta at merge and finish; the waiver file `review-waiver.toml` beside the registry file, the pin-change item scoped to that file only (A15) and the `main`-anchored signer pin; `work.review.attestation` with its floor, `advise` first; `bh work waive` and the operator runbook; real ids for the draft rules, including the ratchet rule | A, E (`select`), C (the guard A12 shares) |
| 4 | **F. Org layer at HQ** | judgment and reminders only; its config key with CFG-1, CFG-7, CFG-8 | D |
| separate | **Off-host push-main re-check** | operator-controlled; anchored at the previously pushed `main`; reads the pushed bead store; re-runs machine items itself; after the GitHub credential and bead-store read questions are answered (section 9) | D |
| deferred | **Actual AI adapter spike** | only on the reopening conditions of section 7 | E |

Hotspots to sequence (INT-4): the loader is shared by A, D and E; `review.py` by C and D;
`tests/stateful_probe.toml` by A and B. A and C can run in parallel; within a molecule,
`check`, `submit` and `merge` stay serialized as today.

## 9. What is explicitly not decided

- Whether the probe's default phases gain `merge` (bh-si8qhh R3 says "consider"; not measured).
- Whether the factory's `passthrough.bd_enabled` stays on; it is operator config, and the
  attestation gate's merge-time re-validation does not depend on it.
- Remote routing of `repo-policy`: not wanted now; a later change is an operator fleet publish
  (CFG-7, CFG-9) and must keep the key fenced.
- Real per-seat independence (a different key per seat). The claim authority names anti-spoof
  tiers, but the spike it cites does not exist in the hive [measured, bh-qiehr2 R4].
- The form of the off-host check (GitHub required check or the operator's Mac), and the closure
  of `hq-h2ri`; both are outside this molecule.
- A built-in LLM rubric; new content detectors beyond the three.
- Making REV-1 deterministic (a review comment from a different seat before a decision bead
  closes); the review ADR leaves it as a follow-up.
- The Actual AI plugin itself, beyond the reopening conditions.

**Open questions for the operator** (raised by the review's must-fixes; this ADR does not guess
them):

1. **The off-host check's read path to the bead store** (must-fix 4). The records are bead
   metadata, so the check needs read access to the hive's pushed bead store from wherever it runs.
   Whether a GitHub-side check or the operator's Mac gets that access, and with which credential,
   is an operator decision. Until it is made, the off-host check claims the git range only: the
   waivers live in the records, so without bead-store access it cannot verify a waiver signature,
   nor that a record exists.
2. **The publish window of the repo-policy key** (must-fix 1). Publication is operator-only, so
   the operator schedules step 2 of section 4.2 against the landing of molecule A's key leaf; the
   window in which every unrefreshed tree runs the slow legacy command lasts until step 4.
3. **Who may withdraw an org rule** (should-fix S-e of the re-review). A repo layer cannot
   (section 3.1); whether a `Withdrawn` entry in the org layer or its source ADR may be written by
   any seat through review, or only by the operator, is an operator decision.

## 10. Consequences and risks

- **The key's gain is structural.** On the inventory it adds no catch over today's probe; its value
  is reuse, carry, a merge-phase run and a loud stale-tree failure (section 4.3). The
  change-dependent class, the larger one, is the probe's, whose silent-pass holes `bh-i3nqe5`
  closed (landed).
- **The inventory is a lower bound.** The 29 beads come from a description filter; a broader
  recall filter found 6 more probable finish-only reds left out of the counts [read in beads,
  bh-si8qhh E2]. The path-to-ADR map's 15.8 % is a lower bound too (bh-si8qhh E9), so it is a
  seed index only; each rule names its ADR explicitly.
- **The load figures of 2026-12-21 are upper bounds**, and detector recall is unmeasured (section
  5): reviewer load may be lower than measured and coverage may be lower than it looks.
- **Check gets slower:** 44 s for the key, plus about 10 s when the narrowed probe also runs and
  the two cannot run side by side (section 4). The ratchet budget caps the key at 90 s.
- **Rollout windows:** from the operator's catalog publish until molecule A finishes and a tree
  is refreshed, the tree drifts and runs the legacy `just check-native` (slow, loud; section
  4.2); the attestation key follows CFG-1, CFG-6, CFG-7 and CFG-8, and `enforce` waits for every reader.
- **Late items, not late reds:** pinning the record to the submit digest means a registry change
  on `main` asks an approved bead only for its delta items at merge or finish (section 5); a
  delta item under `enforce` can still hold a land until it is answered.
- **Only the waiver file needs the operator.** Registry edits, ratchet fixes and repo-layer
  `Withdrawn` entries stay ordinary reviewed changes; under `enforce`, a change to
  `review-waiver.toml` waits for an operator signature (section 5.2).
- **The record is an audit trail, not proof.** Until the off-host check exists, an agent can skip
  the gate on the factory (section 5.2); the gate raises the cost of a mistake, not of a
  determined bypass. Even with the off-host check, a made-up judgment answer passes: it closes
  missing records, forged or replayed waivers, an unsigned pin rotation, and machine items it
  re-runs, nothing more.
- **Dispatch gets more seats:** a dispatcher no longer relays approvals for its own molecule; each
  approval comes from a freshly named `rev/` seat. This costs agents and wall clock, and is the
  price of 8 of the 10 dispatcher-handle approvals becoming visible (section 5.1).
- **The candidate can edit its own registry:** the repo-policy key reads the tree's registry, so a
  dropped key test passes the key; the attestation gate, which loads the registry from the base,
  is what surfaces it (sections 4.4 and 5).
- **A matcher change can move existing selectors.** A selector that moves from its own `fnmatch`
  pattern to the registry's resolved path set can match fewer or more files than before (for
  `src/beadhive/*.py`, 457 instead of 716; section 3.3); the loader molecule pins the examples and
  reports every selector whose resolved set changes.

## 11. Review

The unanchored independent review this decision bead requires (REV-1, briefed per REV-2) ran on
revision 1: the seat `rev/ux1`, given only the ADR, the three spike docs and the repo, recorded
its inputs and verdict on `bh-6x6h2x` (REV-8). Verdict: the direction holds; not acceptable as
written; acceptable after 6 must-fixes. It re-derived the counts derived here (13 of 24, 8 of 10)
and re-checked the glob counts, 1,463 to 1,101 and the spike numbers, and found them matching
[read in beads]. The operator sent the ADR back for the must-fixes; revision 2 addresses each:

| Must-fix | Where revision 2 answers it |
|---|---|
| 1. Rollout order of the key: the two-way drift check, the snapshot generated from live config, `fast_keys` without the key | section 4.2: publish at landing (operator-only), the snapshot regenerated in the landing commit, `fast_keys` with the ignore list, then refresh |
| 2. Tighten-only merge incomplete | section 3.1: a field-by-field merge table; `enforce` a set, so `repo-policy` cannot become `probe` and raising `attest` is additive |
| 3. Waiver pin not moved only along a signed chain | sections 5 and 5.2: a change to the waiver file is operator-signature-only (A15); the pin is read from `main` or the last pushed `main`, never a container |
| 4. Off-host claim overstated | section 5.2: what it closes and does not close; it reads the pushed bead store, never the factory ledger; the read path is open question 1 (section 9) |
| 5. A4 at merge and finish causes late reds | section 5: records pinned to the submit digest; merge and finish ask only for the delta |
| 6. git-glob to `fnmatch` translation cannot work | section 3.3: consumers call the registry matcher or receive resolved path sets; no translation |

Should-fixes taken where cheap and in the same lines: S5 (the status of `bh-i3nqe5` and
`bh-13ds2k`), S6 (acceptance order, in the status block), S13 (a git `:(glob)` oracle test), S15
(filing on GO read as acceptance); nits N1 (the evidence legend), N3 (Actual AI's first
introduction) and N4 (layer 1's independence, section 2). The others stay on the review comment
for the replan.

**Scoped re-review of revision 2.** The seat `rev/zq3`, a fresh reviewer, re-reviewed revision 2
and recorded it on `bh-6x6h2x`: 5 of the 6 must-fixes resolved, must-fix 4 partial, 1 new
must-fix; it re-verified every number against the three spike docs and the derived 10, 8 and 13
[read in beads]. The operator sent the ADR back for those two and three should-fixes; revision 3
answers them:

| Item | Where revision 3 answers it |
|---|---|
| NM1. A15 covered the whole registry file, so every registry edit needed an operator signature | sections 3.1, 5 and 5.2: the pin moves to its own file, `review-waiver.toml`, beside the registry file; A15 covers that file only; sections 4.4, 8 and 10 updated to match |
| M4 (partial). Open question 1 said the check verifies waiver signatures without the bead store | section 9, open question 1: without bead-store access the check claims the git range only |
| S-a. The key leaf lands on A's container, so the drift window lasts until A finishes | section 4.2: the key leaf is A's last leaf; one publish with the profile change; the publish stays operator-only |
| S-e. Who may withdraw an org rule | section 3.1 and open question 3 (section 9): a repo layer cannot; who may write the org-layer entry is the operator's |
| Nit. Section 10 still conditional on `bh-i3nqe5` | section 10: the condition is dropped, since it landed |

**Carried to implementation.** Left for `/bh:replan bh-n2i3i5`, in the re-review's words; each
names the molecule that takes it:

- **S-b** (D): the registry digest includes the pin read from `main`, so a pin rotation after
  submit turns A4 red; leave the pin out of the digest and verify it separately.
- **S-c** (D): the delta record shape needs a per-item or delta digest and a delta-waiver digest,
  and finish on closed leaves.
- **S-d** (A): `phase` is per placement versus a set-valued `enforce`.
- **S-f** (off-host check): the off-host check must bind each bubble's merged second-parent tree
  to the record's tree.
- **S-g** (D): the pin's genesis bootstrap.
- **S2** (C, from the first review): the naming rule versus the guard mismatch, 17 of 24 with
  derived handles (the reviewer's count, not re-derived here); needs bh-minted unique handles.
- **S13** (A, partial): pin the glob grammar, the git `:(glob)` oracle, and wcmatch to consider
  (a reviewer suggestion, unverified).
- **Nits:** the prototype has no `phase` field and checks the floor by tier (A); "cannot be
  written" in section 3.3 is overstated, it has no practical form (A); `git ls-tree` rejects
  `:(glob)`, while `ls-files` and `grep` accept it (A); A14 drops the prototype's
  placeholder-reason refusal (D); N11, the spike doc's line 117 still names the agent key path,
  outside this ADR (a spike-doc fix).

The status stays Proposed, and no implementation bead is filed until acceptance.

[inventory]: ../spikes/artifacts/bh-qiehr2/results/self-review-inventory.md
