# ADR: Review and decision policies for ADRs and decision beads

**Status:** Proposed 2026-12-22, for operator acceptance. Bead `bh-riiyoo`, under `bh-5og32i`
(development-practice policy ADRs from the 2026-12-21 retro).

> This ADR encodes how an ADR, a spike document or a decision bead is reviewed before it is
> accepted, in the shared Policies format defined by
> [Repo test and code invariants as loadable policies](repo-invariants-policies-adr.md). It uses
> the id prefix `REV`. It changes no product code. The one check it names as deterministic was
> opened, read and run against a planted mutation (see REV-3). Every other policy rests on a
> reviewer attesting it, and says so.
>
> **Related:** [Config change policies](config-change-policies-adr.md),
> [Trust, validator and release-ordering policies](trust-validator-release-ordering-policies-adr.md)
> and [Integration drift policies](integration-drift-policies-adr.md) are the other siblings.
> None of them is changed. The
> [Generated artifacts commit policy](generated-artifacts-commit-policy-adr.md) is cited as the
> incident that motivates REV-1 and is not changed.

## Context

The 2026-12-21 retro found that rules which would have prevented repairs lived only in failures,
operator memory notes and agent briefs (bead `bh-5og32i`). Review is the step that should catch
an ADR that overstates what it covers, and the records below show it did so only on a second or
third look. Four incidents, each read from the bead description and its comments.

- **`bh-vzvy5c`, the generated-artifacts decision.** The bead `bh-vzvy5c` closed as merged at
  2026-12-22 06:21:47 UTC. Its review gate `bh-q3y2m6` had been closed 48 seconds earlier with
  the reason `approved by rev/adr`; the author seat on the bead is `dev/adr`. No review text is
  recorded for that approval. A comment added to `bh-vzvy5c` at 07:26 UTC records a later
  independent review by a fresh reviewer, described there as unanchored, with the verdict
  ACCEPT WITH CHANGES. By the comment's own numbering it has 4 must-fix findings (an
  underspecified regenerate entry, no fail-closed behaviour, the config-key rollout, and
  modify/delete conflicts on in-flight branches), 6 should-fix findings and 1 nit. Finding 5
  says the numbers were overstated: the commit-count regex also counted routine regenerations,
  and artifacts alone were 183, not 201. Finding 6 says a claim of 10 of 10 was misleading
  because 2 corpus cases were not cleared. The ADR was amended in `b45f35ddc` and the amendment
  recorded as accepted by the operator in `fbab3114b`. The epic that implements it, `bh-vlre2x`,
  repeats the findings in its description.
- **Self-review by suffix, `bh-w7agl`.** With `work.dispatch.reviewer_cross_seat: hard`, a
  reviewer running as `rev/design-adr` was refused for a bead implemented by `dev/design-adr`
  (a different sub-agent), and the retry as `rev/adr-review-a` succeeded at once. The guard
  compares the text after the role prefix. That is the documented rule
  (`docs/design/roles-rbac-matrix.md`, "dev/alice and rev/alice are the same person in two
  hats"). The bug report asks for a clearer message or a full-seat option, and it is open and
  held behind an intake gate. The self-review warnings of 2026-12-21 that the bead
  `bh-riiyoo` cites: a search of beads for self-review found only `bh-w7agl`, `bh-x9vrg` and
  `bh-8t72`, none dated 2026-12-21. No bead records those warnings (**unverified**; see the last
  section).
- **This molecule's own ADRs, `bh-5og32i`.** Each sibling ADR was reviewed by fresh reviewer
  seats and the findings are on the bead as comments. Counts below are the comment numbering,
  not re-derived.

  | Bead | Recorded verdicts | Must-fix | Should-fix | Defect class |
  |---|---|---|---|---|
  | `bh-dzzefl` | `rev/qx7`, `rev/mk3`: changes requested | 3 and 2 | 6 and 7 | a backstop that does not catch the cited incidents; a statement wider than its scope |
  | `bh-uq32l4` | `rev/hn8`, `rev/wd2`: changes requested; `rev/pq6`: approve | 2 and 1 | 3 and 4 | a test that cannot detect overlap; a note claiming more than the test asserts |
  | `bh-s6la5f` | `rev/jb4`: approve with changes | 0 | 3 | a statement broader than the design it encodes |
  | `bh-4c60i8` | `rev/lc9`: approve with changes | 0 | 3 | a backstop outside the format; a title narrower than the statement |

  The closing comments on `bh-s6la5f` and `bh-4c60i8` record verification by mutation of the
  named tests. The first two ADRs needed two recorded changes-requested rounds each; the last
  two needed one.

**Operator memory notes.** The provenance rule (REV-5) is also carried by the operator memory
note `flag-provenance-of-tech-mentions`, which the memory index dates to an XTDB episode of
2026-10-30. That note is not a repo file and no bead holds it, so it is cited for orientation
only (evidence none).

## Scope

The format's scope field has two parts, paths and change types `add`, `modify`, `delete`,
`any`. An ADR and a spike document are files, so REV-1, REV-2, REV-4 to REV-8 name
`docs/design/**` and `docs/spikes/**`. A decision bead and a review gate are not files. A
decision bead is covered because the ADR it must produce lives under `docs/design/**`; a review
gate is covered by REV-3, which names `**` because the seat names on a gate have no path.

## Evidence levels

REV-4 and REV-5 ask for an evidence level on a claim. The convention already exists in the tree
and this ADR reuses its words and adds none.

| Level | Meaning | Where it is used |
|---|---|---|
| hands-on | built and run here | `docs/spikes/bh-n0tooh-dependency-inventory.md` |
| live | queried at the source (for example registry metadata) | the same spike |
| in use | already in one of our repositories | the same spike |
| docs-level | read in documentation, not tried | `docs/design/host-runtime-release-pointer-adr.md`, provenance table |
| read in code | a named file and line read, not run | the sibling ADRs |
| bead comment | taken from a bead comment, not re-derived | this ADR |
| operator memory note | stated only in a note outside the repo (evidence none) | the sibling ADRs |
| unverified | claimed and not checked | the sibling ADRs |

## Policies

### REV-1 Independent review before an ADR or decision bead is accepted

- **level:** MUST
- **statement:** MUST: an ADR, a spike document or a decision bead is accepted only after an
  independent review by a seat that did not write it, and the review is recorded on the bead.
- **scope:** paths `docs/design/**`, `docs/spikes/**`; changes `add`, `modify`
- **enforcement:** review-attestation item
- **evidence:** `bh-vzvy5c`
- **note:** The gate on `bh-vzvy5c` was approved with no recorded review text, and a later fresh
  review found 4 must-fix findings (see Context). The design of `bh-5og32i` already asks for an
  independent review of every ADR in the molecule, and its four ADRs needed 1 to 2 changes
  requested rounds each (Context table). **What nothing checks:** `bh work approve` resolves a
  review gate and `bh work merge` refuses an unresolved one, but neither reads a review. The
  only record is a bead comment, and nothing requires a decision bead to carry one. A search of
  `tests`, `scripts`, `src` and `packages` for a check on the Status line of an ADR or on the
  Policies heading found none; the only gate that reads `docs/**` is `just lint-md` (key
  `docs`), which checks markdown style and line length. A reviewer approving without a review
  passes every gate.

### REV-2 Brief the reviewer with the artifact, the incidents and the repo, not the conclusions

- **level:** MUST
- **statement:** MUST: an independent review of an ADR or decision bead is briefed with the
  artifact, the bead ids it cites and read access to the repo, and not with the author's
  conclusions, summary of findings or expected verdict.
- **scope:** paths `docs/design/**`, `docs/spikes/**`; changes `add`, `modify`
- **enforcement:** review-attestation item
- **evidence:** `bh-vzvy5c`
- **note:** The review recorded on `bh-vzvy5c` is described by its author as fresh and
  unanchored, and it found 4 must-fix findings that the earlier gate approval did not. That the
  difference came from anchoring is **unverified**: the earlier approval has no text, so what
  that reviewer was given is not known. The rule follows the design of `bh-5og32i`, which names
  an unanchored independent review as its own rule. **What nothing
  checks:** the brief is a message to an agent and is not stored by `bh`. The reviewer's comment
  should list what it was given (REV-8); a reviewer cannot prove it did not see the conclusions.

### REV-3 A reviewer seat never shares the author seat's name after the role prefix

- **level:** MUST
- **statement:** MUST: the seat that approves a bead never carries the same name after the role
  prefix as the seat that authored it, so `rev/x` never approves the work of `dev/x`.
- **scope:** paths `**`; changes `any`
- **enforcement:** repo-policy test `packages/beadhive-core/src/beadhive_core/review.py`
  (runtime guard `ReviewCommands._guard_self_review`, primary);
  backstop `packages/beadhive-core/tests/test_core_review_policy.py`
- **evidence:** `bh-w7agl`
- **note:** `bh work approve` compares the approving actor with the bead assignee by the text
  after the first slash (`person_of`), and refuses under the default policy `hard`. The test
  `test_self_review_is_blocked_by_person_under_the_default_policy` runs `dev/alice`,
  `rev/alice` and `alice` against an author `dev/alice`. It was run here (4 tests selected,
  4 passed). It was then run against a scratchpad copy of the package in which the guard
  returns early at once: the three blocked-case tests failed, and so did the advise-mode test.
  Under the policy `advise` the guard only warns and approves. On 2026-12-22 `bh config get
  work.dispatch.reviewer_cross_seat` on the factory frame printed `advise` (the config layer
  that sets it was not identified), so on that frame this policy is a warning and not a block;
  the code default is `hard` (`packages/beadhive-core/src/beadhive_core/review.py`,
  `ReviewPolicy`). Whether the gate approval of `bh-vzvy5c` by `rev/adr` for author `dev/adr`
  went through because of `advise` is **unverified**; no log was read. **What the guard does not
  catch:** it compares the approver with the bead assignee only, not the commit author, the
  dispatcher that wrote the brief, or a reviewer that is the same agent under a new name. A
  different name does not make a context independent (that is REV-2). It runs at `approve`, not
  at `bh work review`, so the reviewer finds out late. It refuses `rev/x` for `dev/x` even when
  the two agents share no context, which is the open report `bh-w7agl`. The fix for the author's
  side is to pick a reviewer name that differs after the prefix, as the retry in `bh-w7agl` did.

### REV-4 Quantitative claims carry their evidence level and are spot-checked

- **level:** MUST
- **statement:** MUST: a count, rate, duration, date or cost in an ADR, a spike document or a
  decision bead states where it came from and its evidence level, and the reviewer re-derives
  the headline numbers before accepting.
- **scope:** paths `docs/design/**`, `docs/spikes/**`; changes `add`, `modify`
- **enforcement:** review-attestation item
- **evidence:** `bh-vzvy5c`
- **note:** Finding 5 of the review on `bh-vzvy5c` says its counts were overstated (183 artifacts
  and not 201 once routine regenerations were excluded) and finding 6 says a claim of 10 of 10
  hid that 2 cases were not cleared. The evidence-level vocabulary is in the table above. The
  sibling reviews found the same fault in the form of coverage: a note claimed that a test caught
  overlap when it could not (`bh-uq32l4`, rev/wd2) and a static check was listed for incidents it
  does not catch (`bh-dzzefl`, rev/qx7). **What nothing checks:** no script parses a document for
  numbers or for the words of the levels. Spot-checking a number is the reviewer re-running the
  query, and the record is the reviewer's comment (REV-8). This ADR's own numbers (the 183, 201
  and 10 of 10 above, the finding counts and the table) are at level bead comment and were not
  re-derived.

### REV-5 External products in a document say who introduced them and the evidence level

- **level:** MUST
- **statement:** MUST: a document that names an external product, tool or library says who
  introduced it (the operator, the drafter, a reviewer or an existing ADR) and its evidence
  level, and never presents the drafter's own suggestion as an established choice.
- **scope:** paths `docs/design/**`, `docs/spikes/**`; changes `add`, `modify`
- **enforcement:** review-attestation item
- **evidence:** `none`
- **note:** Source is the operator memory note `flag-provenance-of-tech-mentions` (cited in
  Context); no bead or commit records the incident, so the evidence is none and the memory index
  is the only source (**unverified** beyond the index line). The convention exists in the tree:
  the provenance table of `docs/design/host-runtime-release-pointer-adr.md` has the columns
  Introduced by and Evidence level, and `docs/spikes/bh-n0tooh-dependency-inventory.md` says the
  named candidates are the drafter's suggestions and gives each a level. **What nothing
  checks:** no script finds a product name in a document, so a reviewer has to notice a product
  that is named without a source. This ADR follows its own rule: Actual AI and the command
  `actual adr new --policy` were introduced by the operator in the description of `bh-5og32i`,
  and were not tried here (level: bead description).

### REV-6 The reviewer runs the repo gate from a clean checkout

- **level:** MUST
- **statement:** MUST: a reviewer runs the repo validation with bh work review and its run flag
  from a clean checkout, and records the exit code, instead of only reading the diff.
- **scope:** paths `docs/design/**`, `docs/spikes/**`; changes `add`, `modify`
- **enforcement:** review-attestation item
- **evidence:** `bh-dzzefl`
- **note:** `bh work review <id> --run` runs the hive validation command from a pristine
  checkout and defaults to a fresh run; `--no-fresh` may reuse a recorded verdict (read from the
  command help; not run here). The reviewer skill (installed plugin copy, version 0.9.0, not a
  repo file) tells the reviewer to run it and to read the diff, and says nothing about
  independence, seat names or evidence levels. The line limit of 100 columns and the double
  blank line rule reach a document only through `just lint-md`, and the comments on `bh-dzzefl`
  and `bh-uq32l4` report three lines over the limit (108, 125 and 104 columns). **What nothing
  checks:** nothing refuses an approval whose reviewer did not run the gate. The gate reads
  markdown style only for a document; it does not check that a named test exists, that an id is
  unique, or that a policy entry has every field. A green run does not mean a claim is true
  (REV-7).

### REV-7 The reviewer opens each named enforcing check and confirms it fails on the violation

- **level:** MUST
- **statement:** MUST: for every test, script or recipe a policy ADR names as enforcement, the
  reviewer opens it and confirms it fails on the violation the ADR claims, by reading its body
  or by mutating a throwaway copy.
- **scope:** paths `docs/design/**`, `docs/spikes/**`; changes `add`, `modify`
- **enforcement:** review-attestation item
- **evidence:** `bh-uq32l4`
- **note:** The first two sibling ADRs overstated coverage until a reviewer read the body of the
  check: a test that builds both sides of a partition from one function cannot detect overlap
  (`bh-uq32l4`, `rev/wd2`), and a static backstop did not catch the incidents it was cited for
  (`bh-dzzefl`, `rev/qx7`). In `bh-s6la5f` and `bh-4c60i8` the reviewers recorded checking by
  mutation (the closing comment on each bead). **What nothing checks:** whether a reviewer
  did this. A mutation proves a check fails on one change and not that it fails on every
  violation of the rule; REV-3 above shows the limit (the guard is caught only when it is
  removed outright).

### REV-8 Record the review on the bead with the seat, the inputs and the verdict

- **level:** SHOULD
- **statement:** SHOULD: a review comment on the bead names the reviewer seat, what the reviewer
  was given, the verdict, the counts of must-fix and should-fix items, and whether the fixes were
  re-verified.
- **scope:** paths `docs/design/**`, `docs/spikes/**`; changes `add`, `modify`
- **enforcement:** review-attestation item
- **evidence:** `bh-uq32l4`
- **note:** The comment on `bh-uq32l4` that closes the loop reads: three reviewers named, two
  changes requested with 2 and 1 must-fix, one approve, all must-fix fixed and re-verified by the
  approver, and one open cosmetic item. The comment on `bh-vzvy5c` names no seat and gives a
  time only, so a later reader cannot tell who reviewed. **What nothing checks:** no field or
  script requires the comment; the format of these comments is a convention of this molecule.

## Decision

Adopt the Policies format of the invariants ADR (unchanged) and adopt REV-1 to REV-8 as
policies. One is deterministic (REV-3) and only as strong as the policy value `hard`; the other
seven are review-attestation items. None is a bare reminder, because each names the record that
attests it (a bead comment, REV-8), but no checklist carries them yet.

## Counts

| Class | Enforcement | Policies | Count |
|---|---|---|---|
| Deterministic | repo-policy test | REV-3 | 1 |
| Judgment | review-attestation item | REV-1, REV-2, REV-4, REV-5, REV-6, REV-7, REV-8 | 7 |
| Judgment | reminder | none | 0 |
| **Total** | | | **8** |

Deterministic: 1. Judgment: 7 (7 review-attestation items, 0 reminders). MUST: 7. SHOULD: 1
(REV-8). Level is independent of enforcement: REV-1 and REV-2 are MUST with only a reviewer
attesting them.

## Consequences

- A loader can read the eight entries and pass each statement to `actual adr new --policy`.
- REV-3 blocks self-review only where `reviewer_cross_seat` is `hard`. On the factory frame the
  value printed on 2026-12-22 was `advise`; whether to set `hard` there is the operator's
  decision and this ADR does not change any config. Until then the policy is a warning in
  practice.
- The seven attestation items are carried by nothing a reviewer reads. The reviewer skill
  walkthrough (installed plugin copy) lists validation, the diff, the demo and the acceptance
  criteria. Adding independence, the brief, evidence levels and the enforcing-check test to the
  skill and the reviewer brief is a follow-up this ADR requires before the items count as
  delivered. It is outside the repo and is not done here.
- Making REV-1 deterministic would need a check that a decision bead has a review comment from a
  seat that differs from its assignee before close. That is a follow-up and is not designed here.

## Unverified claims

- The self-review warnings of 2026-12-21 named in `bh-riiyoo` are not recorded in any bead
  found; the warning log was not read.
- Why `rev/adr` could approve a bead authored by `dev/adr` (`bh-vzvy5c`): `advise` is a likely
  cause and was not confirmed. Which config layer sets `advise` on the factory frame was not
  looked up.
- What the reviewer of the first gate approval of `bh-vzvy5c` was given, and whether anchoring
  explains the missed findings. The comment on that bead only calls the later review fresh and
  unanchored.
- The round counts and must-fix and should-fix numbers in the Context table follow the numbering
  in each comment. They were not re-derived and the full bead history was not read.
- `bh work review --run` defaults to a fresh run: taken from the command help, not run.
- The reviewer skill was read from the installed plugin copy (version 0.9.0), not from a repo
  file; a later plugin version may differ.
- That no check on ADR status or the Policies section exists is the result of a search of
  `tests`, `scripts`, `src` and `packages` with `grep`; a check under another name could exist.
- The operator memory note `flag-provenance-of-tech-mentions` was not opened; its content here is
  the index line only.
- The unanchored independent review that `bh-riiyoo` asks for is recorded on the bead by the
  reviewer, not by this document.
