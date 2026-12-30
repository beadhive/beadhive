# Remote verdict trust ADR — which backend types' verdicts count as attestations

> **Status: Accepted 2026-12-13** by the operator (GO via DECISION `bh-9isos`, stage 1 scope; bead `bh-buazy`,
> epic `bh-wjscr`). The operator's decisions are recorded under "Operator decisions (decided
> 2026-12-13)". Every
> remote verdict stays **advisory** until the implementation lands (molecule `bh-6l46wa`); it
> never satisfies,
> carries or refuses a gate before then. That is the fast path the operator chose on 2026-12-13
> for the landed
> GitHub Actions lane (`bh-ggzzgt`).
>
> **Implementation molecule:** `bh-6l46wa`. **Out of scope of that molecule:** the `gitea-act`
> backend (a later molecule), `accepts.host_brake`, stage 2 (stage 1 is `gh-actions` phase 2 at
> `submit` and `merge`, shadow first), and the admission identity-lock follow-up, which must land
> before any `accept`.
>
> **Note 2026-12-15:** the admission identity-lock follow-up is met by `bh-nzyd59` (routing ADR
> item 8): a remote gate placement holds the identity lock and no host slot. This note changes
> nothing else in this status.
>
> **Amends:** [Attested Green](attested-green-adr.md) Decision 6, through a dated
> addendum appended to that decision. The rest of that ADR stands as written.
> **Sibling:** `bh-c93ba` (the routing ADR, `validation-routing-adr.md`) decides *where* a
> validation job runs. This ADR decides *what the verdict that comes back counts for*. The two
> meet at one seam: every backend has a **name** (an operator's config entry) and a **type** (one
> of the types below). Routing is keyed by name; trust is configured per name and bounded by type.

## Context

**Offload only relieves the factory if a remote verdict can satisfy a boundary.** While remote
results are advisory, every key that runs remotely still runs locally too. The gate change of
2026-12-12 cut the `submit` and `merge` profiles to `fast` to save local load, and named its own
revert point: "when the GitHub Actions broker backend exists, submit and merge go back to
inner". That revert is only free if the remote verdict counts.

**What Attested Green says today.** Decision 6 puts cross-host attestation out of scope,
because sharing one "needs a real signing story rather than the local, host-scoped MAC this
design uses" ([Attested Green](attested-green-adr.md), "6. Cross-host attestations are out of
scope for v1", `attested-green-adr.md:188-195`; this bead's proposed addendum follows it at
`:197-216`). The trust model ("Trust model — stated plainly", `:218-232`) describes that MAC in
the future tense, and the Consequences defer "the MAC record shape" to an implementation bead
(`:309-310`). The epic description cites the decision at `:178-185`, which no longer matches
this tree: the decision now sits at `:188-195`.

**The MAC was never built.** `src/beadhive/validation_ledger.py` and
`src/beadhive/validation_records.py` contain no HMAC, no key and no signature. A run manifest
(`validation_records.py:296-337`) is plain JSON with `owner.host` and no producer kind. The
local trust root is therefore **process and filesystem trust**: a verdict counts because this
host's `bh` wrote it under the hive's validation root, and any local writer can forge one
(`bh-qpxui` E9). A signed remote verdict is being compared with an unauthenticated local file,
not with a MAC'd one.

**What the landed advisory lane produces** (`bh-ggzzgt`, on `main`):

- `.github/workflows/validate.yml` runs on `push` to `validate/**`. The workflow file and every
  script it runs come from the pushed tree, so the candidate chooses its own validator
  (`validate.yml:11-15`). Its token is `contents: read`; it has no `id-token`, no cache and no
  signature.
- The pushed head is a wrapper commit W over the candidate C. Verdicts name C's commit and tree,
  never W's (`bh-dv4eo` Recommendation 1; `remote_backend.py`, `verdict_identity_problem`).
- One verdict per key shard, schema [`advisory-verdict-v1`](../schemas/advisory-verdict-v1.schema.json):
  `additionalProperties` is false and `schema` is the constant 1 (lines 4 and 160-162). The
  verdict has `backend` (a name), `tree`, `sha`, `key`, `shard`, `run_url`, `outcome`,
  `exit_code`, `junit` (file names) and `counts`. It has **no** `cmd_hash`, fence state, runner
  image, workflow identity, JUnit digest or producer type.
- The setup action enables the bubblewrap fence by `sysctl` and prints `FENCE_STATE`
  (`.github/actions/validate-setup/action.yml:63-75`), but no verdict records it.
- Ingest stores advisory records under `<git-private>/validation/advisory/<tree>/`, where no gate
  reader looks (`validation_records.py:1015-1061`).

**What the four spikes established** (all on this tree under `docs/spikes/`; all advisory):

| Spike | Finding this ADR relies on |
|---|---|
| `bh-qpxui` (verdict signing) | A GitHub Actions job can sign a verdict with Sigstore keyless signing, and an offline verifier with **exact** pins accepts the genuine verdict and rejects tampering, another tree, another ref, another trigger, another repository id and another workflow blob. Shown on cli/cli's material (E3, 13/13) and on beadhive's own run 49051258569 (E12, 8/8); a key-based variant passed 11/11 (E2). `--signer-workflow` is an anchored **prefix** match and must never be used (E4). Dispatch works on any branch, so the ref pin is load-bearing (E5). Every signed verdict of a public repository is a permanent public Rekor entry (E7). The threat model is E10 |
| `bh-uf4cd` (Gitea act compatibility) | Released Gitea (up to 28.4.0) has **no** Actions OIDC issuer, and Gitea `main` has one, unreleased (E8; UNVERIFIED: read from source, not run). Forgejo 15 and later already issues Actions ID tokens (E9). Public Fulcio trusts no Gitea or Forgejo issuer (E8, E9). The runner patches pinned actions, so a SHA-pinned action does not run byte-identical (E3). A default `docker://` job cannot fence (E1) |
| `bh-q442v` (runner capability) | GitHub-hosted runners fence with the `sysctl` or `apparmor` mechanism, as an **interim** enabler: the bwrap fence is due to be replaced by container isolation (E2, Recommendation 1). `docs`, `unit`, `architecture-contracts` and `rust` have no fenced leg by design. `stateful` and `root-composition` fail on the runner for host-coupled reasons, and `architecture-contracts` reads live host config (E4; E5c, E5f, E5g) |
| `bh-dv4eo` (round trip) | Phase 1 (landed) runs the workflow from the candidate's tree. Phase 2 would dispatch the workflow on `main` with the candidate as an input and two checkouts, so the tooling is `main`'s copy (Recommendation 4). *Design, not tested*: the one run of that shape, 49054534587, failed before any key ran, because its tooling came from the candidate's tree (E6; Verdict item 3: "not proven end to end"). Candidate jobs would restore caches only, with `restore-keys` prefix fallback, and the signing job restores nothing (Recommendation 5; section 1, condition 9 narrows this). The fast profile is ~2 min warm, the full fan-out ~7–7.5 min (Recommendation 9) |

## Terms

- **Attestation:** a verdict that may satisfy a landing boundary for one key at one exact tree,
  as a current green or as a carry source, under Attested Green Decisions 1-5 and Amendments 1-2.
- **Advisory:** a verdict that is recorded and shown, and nothing else. It never satisfies,
  carries or refuses a gate. Advisory is the default for every backend type at every boundary.
- **Backend name / type / dispatch shape:** `producer.backend` is the **name** of a routing
  entry, the operator's name for a configured backend (`bh-c93ba` D1; today's lane migrates to
  an entry named `gh-actions`). `producer.type` is one of `local`, `gh-actions`, `gitea-act`,
  `hyperqueue`, `k8s-kueue`. Forgejo is a variant of `gitea-act` (`bh-uf4cd` Recommendation 1),
  not a type of its own. A remote entry's **dispatch shape** is its routing `dispatch` field:
  `candidate-ref` (the workflow runs from the candidate's ref; "phase 1") or `main-with-input`
  (the workflow runs on the integration branch with the candidate as an input; "phase 2").
- **Target:** the branch an operation's validated tree is on, or lands on. For `check`,
  `review` and `submit` it is the bead's (or batch's) own branch, and nothing lands. For `merge`,
  `merge --group`, `bh work finish`, union and `postland` it is the base the land writes. For
  `push-main` and `release` it is the integration branch.
- **Boundaries** (the columns of the acceptance table) are set by the operation's **target**,
  then by its kind. The runtime phase string alone cannot set them, because it does not say
  where the tree lands:
  - `merge-main` is a profile lookup key, never a runtime phase. `validate_cmd` and
    `gate_profile` try `<phase>-main` first only when the caller passes `main_gate`
    (`config_work_settings.py:96`, `:277`).
  - A standalone bead landing on `main` validates with phase `merge` and
    `main_gate=on_main` (`work_merge.py:1358`, `:1407`, `:1418`; `on_main` at `:1651`), after
    its `--no-ff` land and while the merge slot is held (`_postland_bead_rc`,
    `work_merge.py:1351-1426`).
  - A bead merging into an epic container validates only when `work.validation` is
    `conservative`: `revalidate = mode == "conservative" or (on_main and mode != "loose")`
    (`work_merge.py:1652`). Under the default `relaxed` it runs no validation at all
    (`config_work_settings.py:129-136`), and the `bh` hive runs `relaxed`.
  - A batch `merge --group` validates with phase `merge` and **no** main flag
    (`work_group.py:787`, through the helper at `:408-445`), although its base is
    `integration_base` (`:684`), which is `main` for standalone members. The landed tree is the
    validated one (the base must be an ancestor of the batch head, `:472-480`), and nothing
    re-validates after the land.
  - `bh work finish` validates with phase `molecule` and passes no target either
    (`work_merge.py:279-354`), whether it lands on a parent container or on `main`.
  - The union tier validates a new tree on `base` with phase `union` (`worktree_merge.py:264-273`;
    the key path at `work_merge.py:1320`), and `base` can be `main`.

  So a validation falls in the **first** column below that matches, read top to bottom. A
  validation whose target the reader cannot establish counts as `finish`.
- **`landing_boundary`:** that rule is one shared pure function,
  `landing_boundary(phase, target_ref, integration_branch) -> Column`, owned by this ADR. The
  section 6 boundary read filter, the trust seam (section 6) and the router (`bh-c93ba` D4)
  all import it, and nothing else maps an operation to a column. Its contract is an
  **allow-list on normalised full refs**:
  - **Normalise first.** `target_ref` and `integration_branch` are both normalised to a full
    branch ref, `refs/heads/<name>`: a bare `main` becomes `refs/heads/main`, a value already
    under `refs/heads/` is kept, and anything else (a tag, a remote-tracking ref, a sha, a name
    `git check-ref-format --branch` refuses) cannot be established. The two are compared only in
    that form, so `main` and `refs/heads/main` are one target. If `integration_branch` itself
    cannot be normalised, the target cannot be established either.
  - **Three shapes only.** Only three ref shapes are ever recognised positively, by the landed
    branch grammars: a **container** `refs/heads/wt/bead/epic/<id>` and a **bead branch**
    `refs/heads/wt/bead/issue/<id>` (`worktree_git.py:37`), and a **batch branch**
    `refs/heads/wt/batch/<group>` (`work_group.py:36`).
  - **Rows, first match wins.** No target, or one that cannot be established → `finish`. A
    target equal to the integration branch → `finish`, whatever the phase (so union and
    `postland` on `main` are `finish`). `check`, `review` or `submit` whose target is a bead
    branch or a batch branch → `submit`. `merge` (a bead's, or `merge --group`) whose target is
    a container → `merge`. `molecule` whose target is a container → `molecule`. `union` or
    `postland` whose target is a container → `union` or `postland`. **Everything else** →
    `finish`: an unknown phase string, and every other phase-and-target pair (for example
    `merge` onto a bead branch or any other non-container ref, `review` of a container). A
    container is recognised positively, never inferred from "not the integration branch".
  - **Callers pass `target_ref` explicitly; it is never derived from `main_gate`.** `main_gate`
    only selects a `<phase>-main` profile, and `main_gate=False` is no evidence: the batch path
    passes no main flag although its base can be `main`. The standalone bead merge passes its
    `base` (`work_merge.py:1651`), the batch path its base (`work_group.py:684`).
  - **Tests** include: `main` versus `refs/heads/main`, each as the target and as the
    integration branch, under phase `merge` → `finish`; phase `molecule` onto the integration
    branch → `finish`; `merge` onto a non-container ref → `finish`; and a `None` target →
    `finish`.

| Column | Operations | What is validated |
|---|---|---|
| `finish` | every operation whose target is the integration branch, whatever its phase string: a standalone bead's `merge` onto `main` (the `merge-main` profile), a batch `merge --group` onto `main`, a top-level epic's `bh work finish`, union or `postland` on `main`, `push-main`, `release` | a tree that is on, or lands on, the integration branch, and every later exact-tree reuse of it |
| `union` | the union tier of any merge into a container | a new tree the union driver wrote, which no earlier run has seen |
| `postland` | `postland` on a container | the tip after a land whose base moved; the rollback backstop, run while the merge slot is held |
| `submit` | `check`, `review`, `submit` | a bead's or batch's own branch, before review; nothing lands |
| `merge` | `merge` of a bead, or `merge --group` of a batch, into an epic container | the approved tree merged into a container that is not the integration branch |
| `molecule` | `bh work finish` of a **nested** epic into its parent container | the assembled container tree, landing on a container that is not the integration branch |

## Options

**A. Remote verdicts stay advisory forever.** Simple, and it is the status quo. Offload then
never reduces local load: a key run remotely is a key run twice. *Rejected as the end state*;
it remains the default and the rollback.

**B. Trust by authenticated transport.** Accept a verdict because `bh` fetched it from the
GitHub or Gitea API over an authenticated session from the correlated run. *Rejected as a trust
root.* An artifact can be uploaded by any job of the run, including the candidate's shard jobs,
which can squat artifact names with the job token (`bh-qpxui` E10 row 2). The fetch leaves no
record that can be re-checked later, and it pins neither the workflow's ref nor its trigger. It
survives only *inside* Option D, as what a `gitea-act` signing service does before it signs.

**C. Extend Decision 6's MAC to runners.** Give the runners the same symmetric key the local
ledger would use. *Rejected.* A key on a runner is readable by the candidate code running there,
which can then sign anything (`bh-qpxui` E11, "runner-held cosign key"). A symmetric key also
cannot distinguish *which* producer wrote a record. The MAC was scoped to one host by design;
Decision 6 says as much.

**D. A trust root per backend type, a signed verdict, verified at ingest and at use, accepted
only at boundaries the operator opts into.** *Chosen.* `bh-qpxui` shows the signing and the
verification for `gh-actions`. `gitea-act` gets an operator signing service. `local` keeps
today's same-host trust. Types without a trust root stay advisory.

**E. Share attestations between hosts as git notes** (the example in Decision 6). *Not
chosen.* It exports local records, which have no trust root to export (`bh-qpxui`
Recommendation, `local` row). If a fleet host ever needs to share verdicts, it becomes a
backend type of its own, with a signer, through an amendment to this ADR.

## Decision

### 1. Advisory by default; attestation only when every condition holds

A remote verdict is an **attestation** for key K at tree T and boundary B only if **all** of
the following hold. Anything else, including a check that cannot be evaluated, makes it
advisory. No condition has a default that passes.

1. **Decided and built.** `bh-9isos` went GO and the implementation landed. Until then no code
   path reads a remote verdict at a gate.
2. **Opted in at this boundary.** B, the column `landing_boundary` computes from the
   operation's **target** ("Terms"), is in the entry's `accept_at`, and its `mode` is `accept`
   (section 8). Both default to off. B is never taken from the phase string alone, and never
   from the verdict.
3. **A trust root for the type, a trusted dispatch shape, and the entry that ran it.**
   `producer.type` has a trust root in section 3. `producer.backend` names a routing entry of
   that type with a `work.validation_trust` entry of the same type, and that routing entry's
   `dispatch` is `main-with-input` (section 2). Before any verification, the client checks
   `producer.backend` and `producer.type` against its route ledger entry for the run that
   dispatched the job (`bh-c93ba` D8); a mismatch is an identity refusal.
4. **The signature verifies offline**, under the pins of section 5, against the retained bundle.
5. **The validator is pinned** (section 4).
6. **It names this content and this command.** `candidate.tree` equals T, the `tree` argument
   the client passes to `attest` (section 6, "The trust seam"): the tree of the run's `RunRef`,
   computed from local git when the request was built
   (`modules/work/application/remote_push.py:298-299`). `cmd_hash` equals `cmd_hash()` of K's
   command in the local key catalog (`validation_ledger.py:266-268`). Neither value is ever
   read from the verdict to build the lookup.
7. **Green, complete and not vacuous.** `outcome` is `pass`, `exit_code` is 0 and `problems` is
   empty. Every shard is present, reconciled and disjoint. With `junit.expected` true,
   `junit.sha256` is present and equals the digest of the retained merged report, and at least
   one test ran and not all were skipped.
8. **Fenced** (section 7).
9. **No cache that candidate code could have written.** The signing job restored no cache.
   Every candidate job either used no cache (`none`), or restored entries only by **exact key**,
   with no `restore-keys` prefix fallback, and verified each restored entry's content digest
   against a manifest signed by a trusted seeding run of `main`'s own tree (`restore-verified`).
   The check runs from the tooling checkout before any candidate code runs in that job, and a
   miss or a mismatch runs cold. A prefix restore, or an unverified one, is advisory. Why:
   restore-only constrains the workflow, not the code. In phase 2 every candidate runs on ref
   `main`, and its code holds the job's runtime token (`bh-qpxui` E10 row 2), so it can save an
   entry into `main`'s cache scope under a key `main` has not saved yet. A later, different
   candidate's restore-only job would then find it by exact key or by the prefix fallback of
   `bh-dv4eo` Recommendation 5, and a poisoned cache becomes a cross-candidate false green.
   Exact keys alone do not close that, because the poisoner can pre-create the exact key; the
   signed manifest does, because candidate jobs hold no `id-token` permission and cannot sign
   one. The seed manifest is signed under its own workflow identity (`seed_identity`, section 8),
   which must differ from the verdict signer's `identity`, and with its own predicate type. The
   config refuses a `seed_identity` equal to `identity`, so a signed key attestation from a
   candidate's run can never pass as a seed manifest. *Design, not tested*: no seed manifest
   exists yet, so until one is built and shown, only `none` qualifies and phase 2 runs cold
   (`bh-dv4eo` Recommendation 9's cold figures).
   **Note 2026-12-20:** the seeding procedure this condition presupposes (who may seed, what the
   manifest signs, what a candidate leg may do, and what counts) is
   [Amendment LC](#amendment-lc-accepted-2026-12-20--the-seeded-leg-cache), LC.1-LC.5, accepted
   2026-12-20 (decision `bh-gdm9u6`; implementation molecule `bh-00n4zk`). Until that molecule
   lands and a seed is shown, the sentence above still holds.
10. **Fresh.** The signed time is within the TTL (section 5), and not in the future beyond a
    five-minute skew.
11. **Complete provenance.** Every field of section 6 is present with its exact type. A missing
    field fails; it never defaults.
12. **The key is allow-listed.** K is in the entry's `accept_keys`, which defaults to
    empty. Keys with open host couplings on the runner stay off the list until those are fixed:
    today `stateful`, `root-composition` and `architecture-contracts` (`bh-q442v` E4; E5f,
    E5g and E5c). The verifier reads the list from local config, never from the verdict.
13. **A local run still stands before the integration branch.** The hive lands locally
    (`work.landing: local`) and its `work.validation` is not `loose`. Under `loose`, a bead lands
    on `main` with no merge run (`work_merge.py:1652`) and `bh work finish` skips its pre-land
    run (`:291`); under `pr`, the PR's CI takes over the landing run
    (`config_work_settings.py:161-168`). Either removes the local `finish` run that section 2
    relies on, so in that hive `counts` is false for every remote entry. The trust section is
    global-only and cannot see per-hive settings, so this condition is evaluated per hive,
    against that hive's effective config (section 8). Whether it is also a per-hive `problems()`
    refusal is an open operator decision ("Operator decisions").
    **2026-12-29:** [Amendment
    PE](#amendment-pe-accepted-2026-12-29--a-verified-result-is-proof-at-every-gate) keeps this
    condition and ends the claim that a local run stands (PE.4).

**Green only.** A remote red, `error` or `vacuous` verdict is never an attestation, and it
never blocks. The boundary treats K as having no remote verdict and runs it locally, so a
genuine red is still found, by the local run. Blocking on a remote red would let a host-coupled
failure on the runner (`bh-q442v` E5) refuse a tree that is green on the factory.

**Note 2026-12-22:**
[Amendment RR](#amendment-rr-proposed-2026-12-22--the-remote-red-policy-on_remote_red),
**proposed and not accepted**, would let the operator choose, per trust entry and per key, what a
gate does after a decided remote red: a red that passed every check a green would need
(`on_remote_red: local | fail`, with `reproduce` reserved and refused by the schema until it is
built, RR.6). Its default, `local`, is the rule above. Until the operator accepts it and its
implementation lands, the paragraph above holds as written.

### 2. The acceptance table: backend type × landing boundary

The table, like the trust config and condition 13, bounds **remote** types only. A `local`
entry needs no trust entry and may not have one: `counts` is true for every `local` entry at
every column in every hive (section 6, "The trust seam"), which is today's Attested Green.
For the remote rows, "Attestation (opt-in)" means: when every condition of section 1 holds,
and only for the boundaries the operator listed. "Advisory" means advisory under every
configuration: the config refuses to list a column outside `submit` and `merge`, or a `local`
type, rather than ignoring it (section 8), and `counts` answers false for every other advisory
cell, such as a `candidate-ref` dispatch shape (section 6, "The trust seam").

| Backend type (`producer.type`) and shape | `submit` | `merge` | `molecule` | `union` | `postland` | `finish` |
|---|---|---|---|---|---|---|
| `local`: run by this host's `bh` under this hive's validation root (today's Attested Green) | attestation | attestation | attestation | attestation | attestation | attestation |
| `local` record from another host: imported, copied or pushed as a note | advisory | advisory | advisory | advisory | advisory | advisory |
| `gh-actions`, `dispatch: candidate-ref` (phase 1, the landed lane: push-triggered, workflow from the candidate's tree, unsigned) | advisory | advisory | advisory | advisory | advisory | advisory |
| `gh-actions`, `dispatch: main-with-input` (phase 2): `workflow_dispatch` on `main`, two checkouts, signed by the aggregate job, all pins, fenced; entry criterion GH1 met (section 8) | **attestation (opt-in)** | **attestation (opt-in)** | advisory (stage 2 candidate) | advisory | advisory | advisory |
| `gitea-act` (and its Forgejo variant), `dispatch: main-with-input`, operator signing service, prerequisites G1-G3 met | **attestation (opt-in)** | **attestation (opt-in)** | advisory | advisory | advisory | advisory |
| `gitea-act`, any other shape: `dispatch: candidate-ref`, released Gitea with no service, a runner-held key, or no signature | advisory | advisory | advisory | advisory | advisory | advisory |
| `hyperqueue` / `k8s-kueue`, worker on this host, run recorded by this host's `bh` | attestation | attestation | attestation | attestation | attestation | attestation |
| `hyperqueue` / `k8s-kueue`, worker on another host | advisory | advisory | advisory | advisory | advisory | advisory |

**2026-12-29:** [Amendment
PE](#amendment-pe-accepted-2026-12-29--a-verified-result-is-proof-at-every-gate) changes the
`gh-actions` `finish` cell in step 2 (PE.4); until that is built the table holds as written.

Why the columns fall where they do:

- **The column is the target's, not the phase string's.** `merge` here means a merge whose
  target is an epic container, and `molecule` a nested epic's finish into its parent container.
  Every validation whose tree is on, or lands on, the integration branch is in `finish`,
  whatever phase string it runs under ("Terms"): a standalone bead's `merge` onto `main`, a
  batch `merge --group` onto `main`, a top-level epic's `bh work finish`, and union or
  `postland` on `main`. A reader that cannot establish the target treats it as `finish`.
- **`submit` and `merge` accept; nothing whose target is the integration branch does.** Under
  the target rule, every tree that lands on `main` is validated in the `finish` column, and
  that column never accepts a remote verdict. With condition 13 (local landing, not `loose`)
  that run always happens: a molecule member's tree is checked by its top-level epic's finish
  and a batch's by its `merge --group` onto `main`, both before the land; a standalone bead's
  is checked by its merge onto `main`, after the `--no-ff` land but under the merge slot, where
  a red tip is rolled back when the base is safe to rewrite and fixed forward otherwise
  (`_postland_bead_rc`, `work_merge.py:1351-1426`; `:1686-1688`). A remote false green at
  `submit` or `merge` is therefore caught by a local run before the land is kept and before
  the merge slot is released. That local run is Decision 1's confirming run for anything that
  lands, so no remote verdict alone ever keeps a tree on `main`.
- **The one exception is the audited validation bypass**, at a `finish`-column operation: the
  operator's one-shot `--override-validation <reason>` with `--override-as <human>`
  (`work.py:309`; `validation_bypass.py:111-129`: operator-only, one exact bead, phases
  `submit`, `merge` and `molecule` only), or the hive-only emergency `work.validation_bypass`
  mode (`config_work_settings.py:117-126`). Either lands a tree with no local run, on a durable
  audit record. The land then rests on that recorded human decision, not on any verdict: a
  bypass never consults the attested store, and a remote attestation adds nothing to it.
- **Where the local load falls today.** A standalone bead gains at `submit` only, since its
  merge targets `main`. Under the default `work.validation: relaxed` a bead merging into an
  epic container runs no validation (`work_merge.py:1652`; `config_work_settings.py:129-136`),
  so there is nothing to offload there. The `merge`-column runs that do exist under `relaxed`
  are a batch's `merge --group` into a container, which always validates, but with exact-tree
  reuse on (`work_group.py:781-787`): the batch head is the tree its submit saw, so that run is
  mostly a reuse of the submit verdict, local or remote. Accepting at `merge` there mainly lets
  that reuse find a remote `submit` attestation, and offloads a key run only where the reuse
  misses (an expired verdict, a changed command). So stage 1 gains at `submit`, and little more;
  a per-bead merge into a container gains only in a hive that runs `conservative`.
- **Changed 2026-12-29 by [Amendment
  PE](#amendment-pe-accepted-2026-12-29--a-verified-result-is-proof-at-every-gate):** the two
  bullets here and "`finish` is never remote" below (PE.3, PE.4).
- **Phase-sharing does not leak acceptance.** A `--no-ff` land onto an unmoved base reuses an
  exact-tree verdict (Attested Green Decision 4), and `bh work finish` reuses the last member
  merge's verdict for the same container tree (`work_merge.py:279-290`). A remote attestation
  recorded at `submit` or `merge` must not be found by that reuse at `molecule` or `finish`.
  Boundary readers filter remote attestations by the column `landing_boundary` computes from
  the **target** (section 6, "Storage and reads"); exact-tree reuse and Amendment 1 carries go
  through the same filter.
  A phase-string filter would not do: a batch landing on unmoved `main` validates the exact
  tree its submit saw, under phase `merge` with no main flag, and would accept a remote `merge`
  or `submit` attestation for the tree that lands.
- **`union` and `postland` are never remote.** Each validates a tree nobody has validated
  before: the union driver's result, or the tip after a land whose base moved. No remote run
  has seen it, and both run while the merge slot is held. A remote round trip of minutes under
  that slot is the wrong trade, whatever the trust.
- **`finish` is never remote under this ADR** (until [Amendment
  PE](#amendment-pe-accepted-2026-12-29--a-verified-result-is-proof-at-every-gate), PE.4, is built).
  It is the local run that the argument above
  rests on, so opening it would need a different argument, not more evidence for this one. In
  this fleet's profiles `push-main` and `release` select every key (`all`), and the operator
  owns `main`. Opening `molecule` needs its own amendment, with the stage 2 evidence of
  section 8.
- **`local`, and same-host workers, are unchanged.** A broker adapter (HyperQueue, Kubernetes
  with Kueue; [`validation-broker-adr.md`](validation-broker-adr.md)) is a scheduler, not a trust
  domain. When its worker is this host and this host's `bh` records the run, it is a `local` run.
  A worker on another host is a cross-host producer. Until an amendment names its trust root, it
  stays advisory. The likely root is the operator signing service of section 3, checking a
  workload identity token.

### 3. Trust root per backend type

| Type | Trust root | What the verifier checks | Residual |
|---|---|---|---|
| `local` | Same-host process and filesystem trust (`bh-qpxui` E9) | The `(tree, cmd_hash)` ledger lookup, as today | Any local writer can forge a green. It is a cache, not an authorization boundary (Attested Green, trust model). Local verdicts never travel |
| `gh-actions` | Sigstore public-good keyless: the GitHub Actions OIDC token, a Fulcio certificate and a Rekor entry. `trusted_root.jsonl` is pinned by sha256 in config | The pins of section 5 | The candidate still decides its own pass or fail, as it does locally (`bh-qpxui` E10 row 2). Every signed verdict is public and permanent (E7) |
| `gitea-act` | An **operator signing service** that holds a P-256 cosign key off every runner, with its public key pinned in config. Before it signs, the service reads the run's facts from the Gitea API itself (run, workflow path, ref, commit, event, job status), re-derives the candidate's tree from git, and recomputes the validator digest. Forgejo 15 and later already issue Actions ID tokens (`bh-uf4cd` E9, from the Forgejo docs, not run); Gitea has an issuer on `main` only, unreleased (E8). Where a released issuer exists, the service also verifies the job's Actions ID token (`job_workflow_ref`, `ref`, `event`) before signing. Public Fulcio trusts neither issuer, so the service, not Fulcio, is the verifier of that token | `cosign verify-blob --key <pinned>`, then the same verdict policy | Medium. Custody is good. Identity is as good as the service's own checks. There is no public log and no trusted timestamp, so the TTL rests on the service's signed clock. The runner also patches pinned actions (`bh-uf4cd` E3), so `runner.runner_version` is part of the provenance and of the operator's allow-list |
| `gitea-act`, runner-held key | A cosign key on a dedicated, signing-only runner label | as above | **Advisory only, at every boundary.** A key on a runner host is one escape away from candidate code (`bh-qpxui` E11) |
| `hyperqueue`, `k8s-kueue` (cross-host) | None yet | none | Advisory until an amendment |

Prerequisites before a `gitea-act` entry may list a column in `accept_at`:

- **G1.** The signing service exists, with its key in its own custody.
- **G2.** `bh-uf4cd`'s server-side rows are VERIFIED by its Recommendation 6 lab: dispatch, run
  polling, server artifact storage and download, and label matching.
- **G3.** The runner profile of `bh-uf4cd` Recommendation 2 is in place: a dedicated validation
  label, a digest-pinned image, no Docker socket in jobs, and a fence (section 7). The repository
  whose Actions run is one where only refs carrying the validator's workflow directory can run
  workflows (`bh-uf4cd` Recommendation 5).

### 4. The validator is pinned: the whole tree that judges, not only the workflow file

`bh-qpxui`'s `--workflow-blob` pins only the workflow YAML at `buildSignerDigest`. The aggregate
job also runs `write_verdict.py`, and the shard jobs run the runner script and the setup action
(`bh-qpxui` review nit 1). A pin on the YAML alone leaves all of those unpinned. So:

- **A `candidate-ref` dispatch is never an attestation, on any type.** In the landed lane, the
  workflow and every script come from the candidate's tree (`validate.yml:11-15`). The candidate
  chooses its validator, which is `bh-qpxui` E10 row 3, the case B3 shows the production pins
  reject. The same holds on `gitea-act`: a Gitea dispatch reads the workflow from the ref it
  names (`bh-uf4cd` E4, UNVERIFIED: read from the OpenAPI and source, not run), so a
  `candidate-ref` dispatch there runs the candidate's validator too.
- **Phase 2 dispatches on `main`** with the candidate as an input. Every job checks out the
  tooling at `github.workflow_sha` into a separate path and runs every script from there
  (`bh-dv4eo` Recommendation 4). *Design, not tested*: `bh-dv4eo` marks that item NOT TESTED,
  and its one run of the shape (49054534587) failed before any key ran, because its tooling came
  from the candidate's tree (E6). Entry criterion GH1 (section 8) has to show it first.
- **The validator path set** is a fixed list owned by the implementation: the verdict workflow
  file, `.github/actions/validate-setup/`, `scripts/validate_runner.py`,
  `scripts/validate_shard_plugin.py`, the aggregate job's verdict writer, and the modules it
  imports (`beadhive.bootstrap.remote_validation`, `modules.work.domain.remote_validation`,
  `modules.work.domain.advisory_verdict`). Adding a file to the set is a validator change.
- **The validator digest** is the sha256 of the sorted `<path> <git blob id>` lines of that set,
  taken at `workflow.sha`. The signer writes it into the verdict. The verifier recomputes it from
  its own git at the certificate's `buildSignerDigest`, and it requires that commit to be
  reachable from the local integration branch, so the validator came through the gate. The
  result must also be in the operator's `validator_digests` allow-list. An empty allow-list
  refuses `accept` mode; it allows `shadow`. A commit the verifier cannot find locally is a
  failure, not a skip.
- **The same rule on `gitea-act`, with no certificate.** There is no `buildSignerDigest`, so the
  validator commit is `workflow.sha`, which the signing service reads from the Gitea API for the
  run (section 3), never from the job. The service recomputes the validator digest over the
  path set at that commit and signs it. The verifier requires `workflow.ref` to be the
  integration branch and `workflow.event` to be `workflow_dispatch`, recomputes the digest
  from its own git at `workflow.sha`, requires that commit to be reachable from the local
  integration branch, and requires the digest to be in `validator_digests`, exactly as for
  `gh-actions`.
- **Actions are pinned transitively.** The workflow file pins every action by commit SHA, and the
  workflow file is in the digest.
- **Stated residuals.** A validator change that lands on `main` through the normal gate is
  trusted once its digest is allow-listed; that is the explicit operator step `bh-qpxui` E10
  row 3 asks for. GitHub's runner image, and on `gitea-act` the runner's action patcher, are
  outside the digest. They are recorded (`runner.image`, `runner.runner_version`), not pinned.

### 5. Verification: at ingest and again at every use

The verifier is a port with two adapters, Sigstore keyless and pinned key, and one shared
verdict policy (sections 1 and 6). `bh-qpxui` Recommendation item 3 has the same shape. It runs
offline against configured material:

- **`gh-actions` pins**, exactly as `bh-qpxui`'s Recommendation lists them:
  `--custom-trusted-root` (pinned sha256), `--repo`, `--cert-identity` equal to
  `https://github.com/<repo>/<verdict-workflow path>@refs/heads/main` (the exact string, never
  `--signer-workflow` or `--owner`), `--cert-oidc-issuer https://token.actions.githubusercontent.com`,
  `--source-ref refs/heads/main`, the SLSA provenance predicate type and
  `--deny-self-hosted-runners`. Then, on the parsed result, fail closed on any missing field:
  SAN, `buildSignerURI` and `sourceRepositoryRef` equal the pins; `buildTrigger` is
  `workflow_dispatch`; `sourceRepositoryIdentifier` is the numeric repository id;
  `runnerEnvironment` is `github-hosted`; at least one Tlog timestamp exists; and the statement
  subject's sha256 equals the verdict file's.
- **Verdict against certificate.** `workflow.sha` equals `buildSignerDigest`. `workflow.ref`,
  `workflow.event`, `workflow.run_id` and `workflow.run_attempt` agree with the certificate's ref,
  trigger and `runInvocationURI`. `runner.environment` agrees too. Each comparison requires both
  values to be present (`bh-qpxui` E12, the `same()` hardening).
- **`gitea-act` (pinned key).** `cosign verify-blob` with the pinned public key, then section
  4's ref, trigger and validator checks on `workflow`, then the same verdict policy. The
  service's signed `signed_at` is the timestamp. A cosign-key verdict
  without it fails (`bh-qpxui` review nit 4: that mode had no TTL check).
- **TTL.** Attested Green Decision 3's global TTL (default `P1D`), counted from the Rekor
  integrated time (`gh-actions`) or the service's `signed_at` (`gitea-act`), never from the
  verdict's own `created_at`. The entry's `max_age` can only shorten it. The 720 h used in the spike
  transcripts was a verification window, not an acceptance window.
- **JUnit is mandatory when expected.** With `junit.expected` true, a verdict without
  `junit.sha256` fails (`bh-qpxui` review nit 3: the spike verifier passed such a verdict when
  `--expect-junit` was omitted).
- **At ingest and at use.** Ingest verifies the bundle and stores the record (section 6). Every
  boundary that would accept it re-runs the offline verification from the retained bundle,
  re-reads the config pins, and re-checks the TTL. One bundle covers a whole run (section 6), so
  a boundary verifies once per run, not once per key. A retained bundle whose digest differs from
  the record's is a failure.
- **Trusted root refresh** is a config change the operator approves, never automatic: a refresh
  is a trust decision (`bh-qpxui` E10 row 9).

### 6. Provenance fields and schema versions

Two wire documents and one local record. Field types follow the existing contract
(`modules.work.domain.remote_validation`): names `[A-Za-z0-9][A-Za-z0-9._-]{0,127}`, object
ids 40 or 64 hex, `https` URLs.

**a. The shard verdict: yes, a bump, to `remote-verdict-v2`.** `advisory-verdict-v1` cannot
grow: its `schema` is the constant 1 and it refuses unknown fields. A v1 reader therefore
refuses a v2 document rather than misreading it, which is the fail-closed direction. The shard
verdict stays unsigned and relayed. It is what a shard job knows about its own run, and the
signing job folds it into the key attestation (b). v2 is v1 plus:

| Field | Type | Meaning |
|---|---|---|
| `schema` | const `2` | |
| `producer` | `{backend: name, type: enum}` | replaces v1's `backend`; `backend` is the routing entry's name, passed to the run as a dispatch input (b) |
| `cmd`, `cmd_hash` | string; 16 hex | the key's unexpanded command (for example `just attest-<key>`), never a shard's expanded command line; `sha256(cmd)[:16]` |
| `fence` | `{state: fenced \| unfenced \| not-applicable, mechanism: name \| null, checks: {flag, home_hidden, git_readonly, network_closed}}` | asserted by the runner from the four checks of `bh-q442v`'s `fence.py`; a log containing `running UNFENCED` or `hermetic: DISABLED` forces `unfenced` |
| `runner` | `{environment, os, arch, image: {name, version, digest \| null}, runner_version \| null, label \| null}` | `ImageOS` and `ImageVersion` on GitHub; the image digest and runner version on `gitea-act` |
| `cache` | `{mode: none \| restore-verified \| restore-unverified \| save, entries: [{key, exact: bool, manifest_sha256 \| null}]}` | what this job did with the cache; `restore-verified` only for exact-key restores whose digest matched a signed seed manifest (condition 9), checked from the tooling checkout before candidate code ran; the seed and the restore are defined by Amendment LC (LC.1-LC.3), and `save` and `restore-unverified` never count |
| `junit_sha256` | `{<report file name>: 64 hex}` | one digest per report named in `junit` |
| `result_protocol` | `null \| {verdict, reason}` | the `beadhive-validation-result/v1` result, when the hive opts in (section 9) |

Advisory ingest accepts v1 and v2. A v1 verdict is advisory forever: it lacks the fields the
section 1 conditions require.

**b. The key attestation: new, `remote-attestation-v1`, the signed subject.** The aggregate
job writes it once per key, after it reconciles the shards. It never runs candidate code and
restores no cache. One attestation per run signs every key file of the run as subjects. That is
one Rekor entry per run, not per key. *Design, not tested*: the spike signed a single subject.

| Field | Type | Source | Verifier rule |
|---|---|---|---|
| `schema` | const `"beadhive.remote-attestation/v1"` | writer | exact |
| `producer.backend`, `producer.type` | name; enum | the routing entry's name, passed as a dispatch input and echoed by the signer; type is a constant in the validator | before verification, the client checks both against its route ledger entry for the dispatching run (`bh-c93ba` D8), and a mismatch is an identity refusal; then equal to the entry whose pins verified the bundle, and its type; `local` is refused |
| `candidate.commit`, `candidate.tree` | object ids | **first-hand**: the signer resolves them from fetched git objects, never from a shard | `tree` equals T, `attest`'s `tree` argument (computed locally, condition 6), and `commit`'s tree equals `tree` |
| `request.bead`, `request.corr`, `request.wrapper` | name; uuid; object id or null | dispatch inputs | informational; never part of a match |
| `key` | name | dispatch input | equals K |
| `cmd`, `cmd_hash` | string; 16 hex | first-hand: `cmd` is the validator's own key-to-command rule, and the signer recomputes the hash from it | `cmd_hash` equals `cmd_hash()` of K's local catalog command; shard `cmd_hash` values must all agree |
| `outcome`, `exit_code`, `problems` | `pass \| fail \| error \| vacuous`; int or null; list | derived from the shard verdicts | attestation only when `pass`, 0, `[]` |
| `shards` | `{count, reconciled, disjoint, collected_selected \| null, verdict_sha256: [64 hex]}` | derived | `count` equals the planned count; `reconciled`, and for `count` > 1 also `disjoint`, are true |
| `junit` | `{expected, sha256 \| null, tests, passed, failed, errors, skipped}` | first-hand digest of the merged report the signer wrote | `expected` true needs `sha256` (equal to the retained file) and a non-vacuous tally |
| `fence` | `{state: fenced \| unfenced \| mixed \| not-applicable, mechanisms: [name], shards: [{index, state, mechanism}]}` | relayed from the shards; `mixed` when they disagree | section 7 |
| `runner` | `{signer: {…as in a}, shards: [{index, …as in a}]}` | first-hand for the signer, relayed for the shards | `gh-actions`: every `environment` is `github-hosted`; `gitea-act`: label and image digest in the allow-list |
| `workflow` | `{repository, repository_id, path, ref, sha, event, run_id, run_attempt, run_url}` | first-hand from the runner environment | each equal to the certificate (`gh-actions`) or to the service's API read (`gitea-act`) |
| `validator` | `{digest: 64 hex, paths: [string]}` | first-hand, over the tooling checkout at `workflow.sha` | recomputed by the verifier from local git; in the allow-list (section 4) |
| `cache` | `{signer: none, shards: [{index, mode, manifests: [64 hex]}]}` | first-hand for the signer, relayed for the shards | signer `none`; each shard `none`, or `restore-verified` with every manifest digest one the verifier can check against a seed-run signature (condition 9; seed manifest per Amendment LC, LC.1) |
| `result_protocol` | `{applied: bool, verdicts: [{index, verdict, reason}]}` | relayed | section 9 |
| `created_at`, `wall_seconds` | RFC 3339; number | signer clock | informational; the TTL clock is section 5's |

**c. The local stored record: `kind: attested`, its own store.** Ingest writes
`<git-private>/validation/attested/<tree>/<cmd_hash>/<producer.backend>-<run_id>.json` and keeps
the bundle, the attestation file and the merged JUnit report next to it. The record holds the
attestation's fields plus:

- `signature: {format: sigstore-bundle \| cosign-key, bundle_file, bundle_sha256,
  rekor_log_index \| null, attestation_id \| null, trusted_root_sha256 \| null,
  public_key_sha256 \| null, signed_at}`;
- `verification: {verifier, verifier_version, verified_at, pins_digest}`.

**d. The local run manifest: no schema bump.** A run manifest is the execution fact of a local
process (owner pid, lifecycle, admission). A remote verdict is never a run manifest and never
writes `runs/`, `verdicts/` or `carried/`, so `is_qualifying_green` and every existing reader
stay local-only, unchanged. New `bh` writes an optional `producer: {backend: "local", type:
"local"}` on local manifests, for uniform reporting. An absent `producer` means local. That is
sound **only** while the invariant holds that nothing remote writes `runs/`, so the
implementation must enforce the invariant with a test.

**Storage and reads.** The ledger's per-key read (`key_verdict` and the evaluator behind it)
gains a third source after local current and local carried: attested records. It consults that
source only when the column `landing_boundary` computes from the operation's **target**
("Terms") is in the entry's `accept_at`, and K is in its `accept_keys`. The caller passes the
target explicitly, and the reader never derives the column from the phase string. A call
without a target counts as `finish`, so the attested source is not consulted. A carry whose
source is an attested record is itself written to the attested store, under the new tree, and
never to `carried/` (d); it keeps `source.producer`, and the same column filter applies to
it, so neither exact-tree reuse nor carry can move a remote verdict to a stricter boundary.
Carries never chain (Amendment 1).

**2026-12-29:** [Amendment
PE](#amendment-pe-accepted-2026-12-29--a-verified-result-is-proof-at-every-gate) changes this for a
trust entry with `share: true`: a `submit` or `merge` read takes a record of any column, and derives
a carry at each read without writing it (PE.2, PE.3).

**The trust seam.** This ADR owns the seam the router calls (`bh-c93ba` D10) and its real
implementation. An entry is `{name, type, dispatch_shape}`, built from the routing entry, and
`boundary` is always `landing_boundary`'s answer. The policy is built per hive, from that
hive's effective config:

- `counts(entry, key, boundary) -> bool` is the **static** check, used by the router's static
  route check and before a gate runs any key.
  - For a **`local`** entry it is **true** at every column, in every hive, for every key, with
    no trust entry: a `local` entry may not have one (section 8). The trust config, the section
    2 table and condition 13 do not apply to it.
  - For a **remote** entry it is true only when `work.validation_trust.<entry.name>` exists
    with `type` equal to `entry.type`, `mode` is `accept`, `boundary` is in `accept_at`, `key`
    is in `accept_keys`, the type and dispatch shape have an accepting cell for that column in
    section 2 (`dispatch_shape: candidate-ref` is false at every column), and condition 13
    holds for the calling hive, so in a hive that lands by PR or runs `loose` it is false for
    every remote entry. It covers conditions 1, 2, 3 (except the ledger cross-check), 12 and 13.
- `attest(entry, key, boundary, tree, cmd_hash, result) -> Accepted | Advisory` runs at
  **return time**, after the client's route ledger cross-check of condition 3. `tree` is the
  client's tree from the run's `RunRef`, computed from local git when the request was built
  (`modules/work/application/remote_push.py:298-299`), never read from a verdict. `cmd_hash` is
  the hash of K's command in the local catalog. `result` is the routing ADR's `RemoteResult`:
  the `RunRef` plus the verdicts `fetch` returned (`bh-c93ba` D10), with the bundle and the
  signed attestation of section 6 added for the signed shape. Every tree comparison this ADR
  makes, condition 6 and the `candidate.tree` rule of section 6b included, compares against
  the `tree` argument. `attest` re-checks `counts`, then runs every section 1 condition and the
  section 5 verification; `Advisory` carries the failing condition as its reason. Only an
  `Accepted` result is written to the attested store (c).
- A later reader of a stored attested record, by exact-tree reuse or by carry, applies the same
  two steps with its own boundary and its own locally computed tree: `counts`, then section 5's
  re-verification at use.
- Until `bh-9isos` goes GO and the implementation lands, the only implementation is
  `bh-c93ba`'s `AdvisoryOnly`: `counts` is true for every `local` entry and false for every
  remote one, and `attest` always answers `Advisory`.

**The code gap this names** (for the implementation molecule). Today **no** caller passes a
`target_ref`, so under `landing_boundary` every validation is `finish`, which is the safe
answer. Each caller must pass the target explicitly, and none may derive it from `main_gate`:

- `check`, `review` and `submit`, single or `--group`, pass their own branch (a bead branch or
  a batch branch); without it they count as `finish` and accept nothing, which is safe but
  useless;
- the standalone bead merge passes its `base` (`work_merge.py:1651`, where
  `on_main = base == integration`). It passes `main_gate=on_main` to `validate_cmd` and to
  `selective_validation.run` today (`work_merge.py:1358`, `:1407`, `:1418`) for profile
  selection only; the exact-tree reuse lookup gets phase `merge` only (`CheckoutKeyRunner`,
  `:1410-1411`; the `clean_checkout` calls, `:1389`, `:1415-1423`). `target_ref` must reach
  that lookup too;
- the batch path passes its base (`work_group.py:684`) to `_validate_group_checkout`
  (`work_group.py:408-445`, called at `:787`), which today passes no target and no main flag;
- `bh work finish` passes the base it lands on (`work_merge.py:279-354` passes phase `molecule`
  only);
- union and `postland` pass the base they validate on (`worktree_merge.py:264-273`,
  `work_merge.py:1320`; `work_merge.py:402-440`); their columns accept no remote verdict
  (section 8 refuses them in `accept_at`), and on `main` they are `finish`;
- the reader keys on `landing_boundary(phase, target_ref, integration_branch)`, never on the
  phase string `merge` and never on a main flag.

A side effect outside this ADR: because the batch path passes no main flag, a batch landing on
`main` also selects the `merge` profile, not `merge-main`. That is a gate-scope gap in its own
right.

### 7. An unfenced remote run is advisory, always

- **No configuration accepts it.** A verdict whose `fence.state` is `unfenced` or `mixed`, or
  missing, or whose mechanism is not in the operator's `fence_mechanisms` allow-list, is
  advisory at every boundary. Today the allow-list would hold `sysctl` and `apparmor`
  (`bh-q442v` E2).
- **It is not a failure.** An unfenced green is recorded as advisory with a warning line. An
  unfenced red is recorded as advisory red. Neither satisfies nor refuses anything. The boundary
  runs the key locally, exactly as if no remote verdict existed.
- **Keys with no fenced leg** (`docs`, `unit`, `architecture-contracts`, `rust` in this repo;
  `bh-q442v` E4) report `not-applicable`. That state counts only for keys the operator lists in
  `fence_exempt_keys`, which defaults to empty. The verifier reads that list from local config,
  never from the verdict.
- **The fence is asserted, not inferred.** `hermetic.sh` runs **unfenced** and exits 0 when
  `bwrap` is missing from `PATH` (`bh-uf4cd` E1; `bh-q442v` E2). The landed setup action prints
  `FENCE_STATE` and carries on whether or not the fence holds (`action.yml:63-75`). So a fence
  state comes only from the four checks, recorded per shard, and a v1 verdict counts as unfenced.
- **The fence will change.** When container isolation replaces the bwrap fence (`bh-6wwwg3`),
  "fenced" keeps its meaning: the same four checks hold inside the job. `mechanism` then names
  the isolation adapter, for example `container:<runtime>`, and the operator adds it to the
  allow-list. A default `docker://` job on `gitea-act` is unfenced (`bh-uf4cd` E1).
- **Signing is not acceptance.** The signer signs whatever the run produced, unfenced or red
  verdicts included: a signed record that a run was unfenced is useful evidence. Acceptance is
  the verifier's.

#### Amendment F1 (proposed 2026-12-14): the validator, not the candidate tree, writes the fence proof

**Date:** 2026-12-14 · **Status: Proposed.** Acceptance is the operator's; an `Accepted:` line
goes here when the operator accepts it. · **Bead:** `bh-08gx1e` (raised by the `bh-2f0ww3`
dispatcher) · **Amends:** this section (who writes the proof and where) and, by its last
bullet, the validator path set of section 4.

**Why.** Until this amendment the proof was written by the candidate checkout's own isolation
port (`bh-5s1ozj`) and relayed through the verdict. Candidate code could therefore claim
`fenced` with four passing checks without being fenced, in three ways: by changing its own
`scripts/isolation.py`; by writing the `BH_FENCE_PROOF` file from any recipe line that ran
outside the front door; or by dropping the front door from a recipe so that the key read as
`not-applicable`.

**Decision (proposed).**

- **Who writes it: the validator.** The runner from the validator's checkout
  (`tooling/scripts/validate_runner.py` in `validate-dispatch.yml`) runs every command of a key
  from the candidate's tree inside its own bubblewrap fence. That includes the recipe's
  `just --dry-run`, whose backticks are candidate code. The fence is built from the validator's
  copies of `scripts/isolation.py` and `scripts/isolation-profiles.toml` (the `gate` profile),
  never the candidate's. It selects `bwrap` explicitly and never falls back to an unfenced run:
  without bwrap it exits 125 and the key does not run. The four checks run inside a fence built
  from the same arguments, and the result is recorded before the command starts. The
  candidate's own `scripts/isolate` still fences its legs, nested inside the validator's fence,
  but its proof is never requested.
- **Where: outside anything the candidate can write.** The proof goes to
  `$RUNNER_TEMP/bh-validate/fence/fence-proof.json`, which the fence's tmpfs `$HOME` hides and
  no bind exposes. The port refuses to start a fence whose proof path lies inside one of its
  writable binds (the checkout, the scratch root, the uv cache, the report directory), because
  a proof the command could rewrite after the checks proves nothing. The verdict step reads the
  proof from that path.
- **The candidate is never told.** `BH_FENCE_PROOF` is removed from the key's environment, and
  no variable holds the proof path. This holds in fenced legs and in `not-applicable` legs.
- **`not-applicable` is the validator's list, not the candidate's recipe.**
  `FENCE_NOT_APPLICABLE_KEYS` in the workflow (`architecture-contracts docs rust unit`) names
  the keys the validator runs without its fence. A test pins that list to the keys whose recipes
  have no fenced leg. Those keys are `not-applicable` whatever their job writes: the verdict
  writer and the attestation writer both cap them (`remote_attestation.fence_for_key`). For any
  other key, a shard that says `not-applicable` counts as `unfenced`.
- **No candidate code on the bare runner of a fenced key before the proof.** The setup action
  brings the fence up first. It then runs the candidate's `uv sync`, whose build hooks are
  candidate code, inside the validator's containment: the same fence with the host network kept
  for the downloads, so a proof could never call it fenced. Both the fence and the containment
  hide the container-runtime sockets, because a process that reaches one controls the host.
  Neither runs the cache-locality helper, which would run the checkout's Python outside the
  fence.
- **No host socket under `/run` reaches into the fence.** A read-only `/` still lets a fenced
  process `connect()` to every host unix socket, and the independent forgery review of this
  amendment found the forgery that follows: through the host user's session bus
  (`/run/user/<uid>/bus`), `systemd-run --user` ran a command OUTSIDE the fence, as the host
  user, that rewrote the validator's proof after the checks had passed. The validator's fence
  and its containment therefore lay a tmpfs over `/run` (and so `/var/run`), which hides the
  user's session bus and systemd manager, the system bus, the ssh and gpg agents and the
  container runtimes at once. Only the resolver file that `/etc/resolv.conf` points into is
  re-bound, read-only, so the containment's `uv sync` keeps DNS. The fence also starts a new
  session, so the command cannot push input into a terminal. A live test pins that no socket of
  the host user's runtime directory, nor the system bus, is visible inside the fence, and that
  the `systemd-run --user` escape writes nothing.
- **The staged JUnit artifact holds regular files only.** The report drop zone is writable
  inside the fence, and the staging step's `cp` would follow a symlink planted there to any
  file on the runner. Symlinks are skipped.
- **The validator path set (section 4) gains `scripts/isolation.py` and
  `scripts/isolation-profiles.toml`.** `scripts/isolate` and `scripts/hermetic.sh` are not
  added, because the validator never runs them. The validator digest therefore changes, and the
  new one is recorded on `bh-08gx1e` per `docs/runbooks/validator-digest-allow-list.md`.
  Allow-listing it is the operator's step.

**Accept mode stays blocked.** Until a follow-up closes the artifact-squatting residual
below, no fenced remote verdict may be accepted: F1 makes the proof the validator's, but the
attestation still relays verdict artifacts that a non-fenced job of the same run can have
uploaded first. Moving `mode` to `accept` for any key is gated on that follow-up, whatever this
amendment's status.

**Residuals (stated, not closed by F1).**

- **Artifact squatting by the run's non-fenced jobs (blocks accept mode).** The shard jobs of
  `not-applicable` keys, the rust key's toolchain step and the collect jobs still run candidate code
  on the bare runner, holding the job's runtime token. That code can upload a fake verdict under a
  fenced key's artifact name before the real shard does (the squatting of Option B; `bh-qpxui` E10
  row 2). F1 closes the path through the proof but not that one. Closing it needs either every job's
  candidate code inside a validator containment with no route to the token, or verdict artifacts
  bound to the job that wrote them. Until then, a `fenced` attestation is only as strong as the
  weakest job of its run, and accept mode stays blocked (above).
  - **2026-12-15, `bh-m0ze1f`: fenced verdict artifacts are bound to their jobs.** The plan
    puts the fenced keys' shards in their own job (`shard`) and the `not-applicable` keys'
    shards in another (`shard-unfenced`). After its upload, each fenced shard writes the
    artifact's id to its own slot of the `shard` job's outputs (`verdict_id_00` to
    `verdict_id_63`). Job outputs are per job, so no other job can write them. The attest job
    downloads the fenced verdicts by those ids. It counts a fenced verdict only when the
    verdict is bound and still holds its name. It refuses an unbound, overwritten or replaced
    verdict, and that key is `error`, never a pass. The plan refuses a request with more than
    64 fenced shards. An upload retry still overwrites whatever held the name, so the artifact
    that gets bound is the fenced job's own, and the bind step warns that the retry happened.
    `tests/test_verdict_artifact_squatting.py` replays the attack: an unfenced job's candidate
    code uploads a fenced pass for a fenced key whose real run failed. Before the fix it was
    signed as a fenced pass; now it is refused. What remains: a `not-applicable` key's verdict
    is still read by name, so one unfenced job can forge another's. That is no stronger than
    a key forging its own (row 2), and those keys are capped `not-applicable`. A sharded key's
    collect document is still written by an unfenced job. The bound ids rely on GitHub merging
    a matrix job's outputs across its legs with a non-empty value winning. That is documented
    behaviour, but no run has exercised it yet; the first GH1 rerun after the land confirms it.
    Lifting the block on accept mode is the operator's decision.
  - **2026-12-16, `bh-kw7p2o`: the collect document is written by a job that runs no candidate
    code.** A sharded key's collect job now needs only the plan and runs beside the shards. It
    still runs candidate code (the collection), so it only uploads the selection
    (`selection-<key>-of-<count>`: the collected test ids and counts) as data. A new `partition`
    job runs after the shards and the collect job. It checks out the validator only, runs only the
    validator's `validate_runner.py partition` and collect document writer over the downloaded
    artifacts, and writes the collect document. The partition check is unchanged in strength: a
    missing, duplicated or extra test id, a missing shard list or a failed collection makes the
    document `error` and fails the run. What remains: the selection itself is still produced by
    candidate code, as it always was, and the collect document is still read by name: a
    candidate job that uploads under that name first is replaced only by the partition job's
    upload retry (`overwrite`). That is no weaker than before, when the collect job, which runs
    candidate code, wrote the document itself.
  - **2026-12-17, `bh-f0r49c`: the collect document is bound to its partition job.** The
    residual above is closed with the `bh-m0ze1f` scheme. After its upload, each partition leg
    writes the collect document's artifact id to its own slot of the `partition` job's outputs
    (`collect_id_00` to `collect_id_31`), which no other job can write. The attest job no longer
    downloads `collect-*` by name: it downloads the collect documents by those ids, beside the
    fenced verdicts. A squat by the collect job is overwritten by the partition job's upload
    retry, which binds its own upload and warns. When every partition upload fails, or the
    bound document is replaced later, no collect document is bound and the key is `error`,
    never a pass. The plan refuses a request with more than 32 sharded keys.
    `tests/test_collect_document_squatting.py` replays the attack: the collect job uploads a
    `collected` document that hides a selected test no shard ran, and the partition job's
    uploads are lost. Before the fix the key was signed as `pass`; now it is refused. What
    remains: the selection is still candidate data (above). The client still fetches the
    collect document by name to reconcile the shard verdicts it reads, outside the validator;
    the attestation it verifies is the one the attest job wrote from the bound document.
- **Host sockets: the `/run` class is closed, two narrower ones remain.** The user-bus forgery
  the review found, and every other host socket under `/run`, is closed by the fence's private
  `/run` (above). Two cases stay outside it. A host unix socket kept elsewhere is visible
  through the read-only `/` (for example a Nix daemon's `/nix/var/nix/daemon-socket`; a hosted
  runner has none, and the masks cover the container runtimes wherever they live). And the
  download containment keeps the host network namespace, so during the setup's `uv sync` the
  host's abstract unix sockets (an X server's `@/tmp/.X11-unix/*`, for example) stay reachable;
  the closed fence the key runs in has its own network namespace and reaches none.
- **Escapes from the fence itself** (a kernel or bubblewrap bug) are outside the four checks.
- **Keys that need the network in an unfenced line.** `root-composition`'s release smoke
  (`uv build`, `uv run --with`) resolves packages from the index. Inside the validator's closed
  fence it is expected to fail remotely until those lines run offline. The key is already off
  `accept_keys`.
- **Nesting on a hosted runner.** The candidate's bubblewrap legs now start inside the
  validator's fence. A GH1 rerun after this amendment lands confirms that nesting on
  `ubuntu-24.04`.
- **Phase 1 (`validate.yml`)** runs the same runner from the candidate's own tree, so there the
  "validator" is the candidate. That is unchanged: a `candidate-ref` dispatch is never an
  attestation (section 4).

### 8. Opt-in configuration and staging

Every switch is off by default. The trust configuration is fleet-level and operator-approved,
because a pin, an allow-list entry or a trusted-root refresh is a trust decision.

**Where it lives: `work.validation_trust.<entry-name>`** (`bh-c93ba` D3). It is a sibling of the
routing section, with one entry per routing entry **name**, and holds the fields below. A
`work.validation_remote.trust` block, if one is implemented before routing lands, migrates
there unchanged (`bh-c93ba` D1, D3). The section is read from the **global layer only**. An
entry in a per-hive or host layer is a `problems()` refusal, loud, never a silent drop
(`bh-c93ba` failure row 25).

**Narrowing is by routing, not by a second trust layer.** A hive narrows trust by leaving the
entry out of its own routing `backends` list. A trust entry whose name matches no routed entry
in a hive is **inert** in that hive: it is never consulted, it is not refused, and that hive's
`bh doctor` notes it. A hive or a host can also switch routing off with `enabled: false`
(`bh-c93ba` D1; its failure row 26 lists the only host-settable fields). There is no per-hive or
per-host trust value. An earlier draft of this section let a host's config "only narrow" the
fleet entry. That rule is withdrawn for the routing ADR's, because global-only is the safer of
the two: a narrow-only layer needs per-field merge rules and a reader that proves each override
is narrower, and that reader would itself be trust-bearing code. Layered lists replace the lower
layer's list whole (as routing's `backends` does, `bh-c93ba` D1), so a host list meant to remove
one item could as easily add one. Global-only has no merge to get wrong, and routing already
gives every hive and host a way to opt out.

**Per-hive checks, on each hive's effective config.** A global-only section cannot see which
entries a hive routes, nor its `work.landing` or `work.validation`. So the checks that need
those run per hive, on that hive's effective config (the global trust section plus that hive's
effective routing and `work` settings):

- **A name match with a different `type` is refused** (`problems()`, loud): a trust entry
  whose name equals a routed entry's name must carry that entry's `type`, so a renamed or
  retyped backend is re-approved, not inherited. This is the only refusal for a trust name in
  a hive. A name that matches no routed entry is inert (above), never refused.
- **Condition 13**: in a hive whose effective `work.landing` is `pr` or whose effective
  `work.validation` is `loose`, `counts` answers false for every remote entry, so the key runs
  locally, which is the fail-closed direction, and that hive's `bh doctor` notes each
  `accept`-mode remote entry it routes as inert. Whether the hive's config is **also** refused
  is an open operator decision ("Operator decisions"); both options fail closed.

Every field left out takes the off value the first entry shows.

```yaml
work:
  validation_trust:                # global layer only; one entry per routing entry NAME
    gh-actions:                    # the routing entry's name (bh-c93ba D1)
      type: gh-actions             # must equal the routing entry's type; local is refused
      mode: off                    # off | shadow | accept
      accept_at: []                # subset of [submit, merge]; other columns are refused
      accept_keys: []              # keys whose verdicts may count; empty counts none
      max_age: null                # ISO-8601; null = the global TTL; may only shorten it
      fence_mechanisms: []         # e.g. [sysctl, apparmor]
      fence_exempt_keys: []        # keys with no fenced leg that may report not-applicable
      validator_digests: []        # empty refuses accept mode
      pins:                        # type-specific (section 5)
        repository_id: null
        identity: ""               # the exact certificate identity, ending @refs/heads/main
        trigger: workflow_dispatch
        trusted_root_sha256: ""
        seed_identity: ""          # cache-seeding workflow's identity, never equal to identity;
                                   # empty: only cache none (Amendment LC: LC.1, LC.5)
    factory-gitea:                 # a hypothetical gitea-act routing entry
      type: gitea-act
      mode: off
      pins:
        public_key_sha256: ""      # the signing service's key
        runner_labels: []
        image_digests: []
        runner_versions: []
```

**2026-12-29:** [Amendment
PE](#amendment-pe-accepted-2026-12-29--a-verified-result-is-proof-at-every-gate) adds `share` (PE.3)
and, in step 2, `finish` to `accept_at` (PE.4).

**Note 2026-12-22:**
[Amendment RR](#amendment-rr-proposed-2026-12-22--the-remote-red-policy-on_remote_red),
**proposed and not accepted**, would add two fields to a trust entry, `on_remote_red` and
`on_remote_red_keys` (RR.1), with a reader floor (RR.7). Until the operator accepts it and its
implementation lands, an entry keeps the fields it has today, and any other field is refused.
Those are the fields above plus two that later amendments added: `shadow_at` (Amendment S1B,
1b.6) and `release_push` (Amendment RX, RX.6).

The dispatch shape is not a trust field. It is the routing entry's `dispatch`, and `counts`
reads it from the entry it is passed: only `main-with-input` can count (section 2).

- **`off`.** Today's behavior, byte for byte. Attested records, if any exist, are ignored.
  Setting `mode: off`, `accept_at: []` or `accept_keys: []` is the rollback.
- **Refusals.** `problems()` on the global section refuses, loudly: a column outside
  `[submit, merge]` in `accept_at`; `local` as a `type`; a `seed_identity` equal to
  `identity` (Amendment LC, LC.1: the seed workflow's signer, never the verdict signer); and
  any `work.validation_trust` value set in a per-hive or host layer. Per hive, on the effective
  config, it refuses a name match with a different `type` (above). A name
  that matches no routed entry is inert, not refused, and condition 13 is the per-hive check
  above.
- **`shadow`.** Remote verdicts are verified and recorded with the result of every section 1
  check, and the local run still runs at every boundary. The report shows agreements and
  disagreements per key. Stage 1 starts here.
- **`accept`.** Attestations may satisfy the listed boundaries.
- **GH1, the entry criterion for `gh-actions` phase 2.** Before `shadow`, and so before the
  accepting row of section 2: one phase-2 run, dispatched on `main` with the two-checkout shape
  of section 4 (tooling at `github.workflow_sha`, the candidate by its `sha` input), signed by its
  aggregate job, whose bundle passes the section 5 offline verifier with the production pins, and
  whose verifier rejects the same attestation against another tree. Phase 2 is design until then
  (`bh-dv4eo` Verdict item 3). The config schema cannot check this; the operator does not set
  `shadow` before the run is recorded on the implementation molecule.
- **Stage 1** (this ADR, if accepted): `gh-actions` phase 2 (`dispatch: main-with-input`) at
  `submit` and `merge`, after GH1, `shadow` first, then `accept` when the operator chooses.
  Under `work.validation: relaxed` the `merge` column runs only for a batch's `merge --group`
  into a container (section 2, "Where the local load falls today"). `gitea-act` follows once
  G1-G3 hold.
- **Stage 2** (a future amendment, not decided here): `molecule` for `gh-actions`, which under
  the target rule means a nested epic's finish into its parent container only. Entry evidence is
  shadow agreement on every key the `molecule` profile selects, with no green the local run
  contradicted, and the host-coupled failures of `bh-q442v` rows 6-12 fixed (`bh-dv4eo`
  Recommendation 10). `union`, `postland` and `finish` are not candidates.
- **Sign only what may be consumed.** The client asks the workflow to sign (a dispatch input,
  default false) only when the entry's `mode` is `shadow` or `accept`. That bounds the public
  Rekor volume (`bh-qpxui` E7 and Recommendation item 2).

### 9. `beadhive-validation-result/v1` and the remote verdict shape

**What v1 is.** A local, per-process refinement channel. When a hive opts in
(`work.validation_protocol: beadhive-validation-result/v1`, default `none`;
`src/beadhive/modules/config/contracts.py:1579-1585`), `bh` exports `BH_VALIDATION_RESULT_PATH`
to the validation command (`validation_records.py:40-43`, `:653-655`). The command may write
`{"protocol", "version", "verdict": green|red|none, "reason"}` there. `finish_run` folds it into
the run's verdict (`:575-626`): it can replace the exit code's verdict with `red` or with
`none` (an infrastructure result). It can never produce `green` without exit 0, and it rejects
unknown keys (`parse_protocol`, `:629-650`). It carries no tree, key, command hash, run or
producer, and no signature. *The bead cites `contracts.py:769`; that file is now
`src/beadhive/modules/config/contracts.py`, and the field sits at `:1579`.*

**How the two relate.** The protocol is an *input* to a verdict. The remote verdict is a
*record* of one. They stay separate contracts, and neither embeds the other:

- A remote job is a producer of the same fold. When the hive opts in, the runner sets
  `BH_VALIDATION_RESULT_PATH` for the key command exactly as the local runner does, and folds the
  result with the store's own `parse_protocol`, imported rather than re-implemented (as the
  bootstrap CLI already imports the store's verdict parser).
- The mapping to remote outcomes is fixed. Protocol `green` with exit 0 is `pass`. `red` is
  `fail`, whatever the exit code. `none` is `error`: never `pass`, never `fail`, never an
  attestation, never a block, matching the local rule that `none` is not a qualifying green
  (`validation_records.py:800-811`).
  Absent or invalid output falls back to ordinary exit semantics, as it does locally.
- The folded outcome goes in `outcome` and `exit_code`, and the raw protocol verdict and reason
  go in `result_protocol`. The protocol file itself never travels.
- The v1 protocol is **not** widened to carry identity or provenance. Its four-key shape and its
  unknown-key refusal are deliberate. Identity and provenance belong to the verdict documents of
  section 6.

### 10. The local MAC: not a prerequisite, and superseded for anything cross-host

The MAC that Decision 6 and the trust model describe **need not land first**. For cross-host
trust it is **superseded** by the per-type roots of section 3.

- **It was never a cross-host story.** A host-scoped symmetric key cannot be shared with a runner
  without handing it to candidate code (Option C). Decision 6's own reasoning says cross-host
  needs "a real signing story".
- **Remote records do not need it.** The MAC was to defend against corruption and accidental
  reuse, such as a torn write or a record applied to the wrong tree ("Trust model — stated
  plainly", `attested-green-adr.md:225-226`). For an attested record, the signature over the
  verdict bytes does that, and does it better. Tree, key and `cmd_hash` sit inside the signed
  bytes, and every consuming boundary re-verifies the bundle (section 5).
- **Local records are unchanged.** Same-host process and filesystem trust, stated plainly: a
  cache with correct invalidation, not an authorization boundary. If a MAC is ever built, it is a
  local corruption check that changes nothing in this ADR. Whether to build it is backlog, not a
  dependency.
- **Local verdicts never travel.** No local record is exported as an attestation, whether as a
  git note, a copy or a push. A host that needs to share verdicts becomes a backend type with a
  signer (Option E).

### 11. Fail-closed edges

| Edge | Outcome |
|---|---|
| A provenance field is missing, or has the wrong type | advisory; nothing defaults (1.11) |
| The signer identity matches only by prefix (`--signer-workflow`, `--owner`) | never used; the exact identity string is pinned and re-checked on the parsed certificate (`bh-qpxui` E4) |
| The workflow was dispatched from another branch, or a modified copy ran | the ref and `--source-ref` pins reject it (`bh-qpxui` E5, R2, R8, B3) |
| A `pull_request_target` or push run | the `buildTrigger` pin is `workflow_dispatch` (`bh-qpxui` E6, R5, B5) |
| The validator came from the candidate | a `candidate-ref` dispatch is never accepted, on `gh-actions` or `gitea-act`; the `main-with-input` validator digest must be allow-listed and its commit reachable from local `main` (section 4) |
| `producer.backend` or `producer.type` differ from the route ledger entry that dispatched the run | identity refusal before any verification; advisory (1.3; `bh-c93ba` D8) |
| Unfenced, `mixed`, an unknown mechanism, or a v1 verdict | advisory (section 7) |
| A candidate poisoned `main`'s cache scope for a later candidate | the signer restores nothing; a shard counts only with cache `none` or `restore-verified`: exact keys, no `restore-keys` prefix fallback, each entry's digest matched against a manifest signed by a `main` seeding run, which no candidate job can sign (1.9). A prefix, unverified or `save` cache is advisory. The residual is the candidate's own job, which can make its own tests pass (`bh-qpxui` E10 row 2) as a local run can; it is bounded by the local `finish` run before the land is kept (section 2). A seed manifest signed under the verdict signer's own identity is refused by config (1.9) |
| A verdict replayed against another tree, or naming W | the tree, key and `cmd_hash` in the signed bytes are compared with locally computed values (the tree is `attest`'s `tree` argument, from the run's `RunRef`); W is never a match (1.6) |
| A verdict replayed from another repository or a fork | the numeric repository id pin (`bh-qpxui` E10 row 10) |
| A verdict replayed later | the TTL from the Tlog or the service's signed time, and future-dated times refused (section 5) |
| A verdict replayed at a stricter boundary | the column filter on reads, exact-tree reuse and carries (sections 2 and 6) [Amendment PE](#amendment-pe-accepted-2026-12-29--a-verified-result-is-proof-at-every-gate) widens this for `share: true` below the integration branch (PE.3). |
| A validation whose target is the integration branch under a non-`finish` phase string: a standalone bead's `merge` onto `main`, a batch `merge --group` onto `main` (phase `merge`, no main flag), a top-level `bh work finish` (phase `molecule`), union or `postland` on `main` | the column is the target's, so it is `finish`: the attested source is never consulted and the key runs locally (Terms; section 6, "The code gap this names") [Amendment PE](#amendment-pe-accepted-2026-12-29--a-verified-result-is-proof-at-every-gate) changes this only in step 2 (PE.4). |
| A caller that passes no target, or a target that cannot be normalised to `refs/heads/<name>` (a tag, a sha, a remote-tracking ref) | counts as `finish`; the attested source is not consulted |
| `main` given as the target and `refs/heads/main` as the integration branch, or the other way round | both are normalised before the comparison, so it is the integration branch: `finish` |
| Phase `merge` onto a ref that is not a `wt/bead/epic/<id>` container (a bead branch, any other branch), or any other phase-and-target pair outside the allow-list | `finish`: a container is recognised positively, never inferred from "not the integration branch" (Terms) |
| A union or `postland` tree on any base | never remote: a new tree no remote run has seen (section 2) |
| A key outside `accept_keys`, including the host-coupled `stateful`, `root-composition` and `architecture-contracts` | advisory (1.12) |
| The hive lands by PR, or runs `work.validation: loose` | `counts` is false for every remote entry in that hive, evaluated per hive on its effective config, and its `bh doctor` notes each routed `accept`-mode remote entry as inert; the local `finish` run would not exist (1.13; section 8). Whether the hive's config is also refused is an open operator decision ("Operator decisions") |
| A `finish`-column operation under the audited validation bypass (`--override-validation`, or the emergency `work.validation_bypass` mode) | the tree lands with no local run, on the bypass's durable audit record; the attested store is not consulted, so no remote verdict plays a part (section 2) |
| The verdict and the certificate disagree | the cross-check (section 5) |
| A self-hosted runner on `gh-actions` | `--deny-self-hosted-runners` and the `runnerEnvironment` re-check |
| The JUnit report is missing, vacuous, or its digest is wrong | advisory (1.7) |
| Shards are missing, or do not reconcile or are not disjoint | `error`, advisory (`remote_backend.py`, `reconcile_shards`) |
| A cosign-key verdict without a signed time, or an old one | advisory (section 5) |
| A remote red | never blocks; the key runs locally (section 1). [Amendment RR](#amendment-rr-proposed-2026-12-22--the-remote-red-policy-on_remote_red) (proposed, not accepted) would make this the default `local` of an operator setting `on_remote_red`. Under [Amendment PE](#amendment-pe-accepted-2026-12-29--a-verified-result-is-proof-at-every-gate), a recorded one also refuses a shared result (PE.3, as built). |
| Trust config absent, invalid, or naming a refused column | off for that entry; a refused column is a config validation error, not a silent drop |
| A `work.validation_trust` entry set in a per-hive or host layer, naming `local` as its `type`, or whose name matches a routed entry of a different `type` in a hive (checked per hive, on its effective config) | refused by `problems()`, loud (section 8; `bh-c93ba` failure row 25) |
| A `work.validation_trust` entry whose name matches no routed entry in a hive | inert in that hive, never consulted and not refused; that hive's `bh doctor` notes it (section 8) |

## Consequences

- **Local load falls only where it is accepted, and only where a local run exists today.**
  Stage 1 removes the key runs that a verified remote attestation covers at `submit`, once per
  bead or batch. A batch's `merge --group` into a container always validates, but with
  exact-tree reuse on (`work_group.py:781-787`), so it mostly reuses its submit verdict, local
  or remote, and adds offload only where that reuse misses. Under the default
  `work.validation: relaxed`, which the `bh` hive runs, a per-bead merge into a container runs
  no validation (`work_merge.py:1652`; `config_work_settings.py:129-136`), so accepting at
  `merge` saves nothing there; it saves the per-bead container merge runs only in a hive that
  runs `conservative`. That is the offload the 2026-12-12 gate change's revert point ("submit
  and merge go back to inner") counts on.
  Every validation whose target is the integration branch still runs locally (save the
  audited bypass of section 2), as do union, `postland` and nested-epic `molecule` runs. So a
  standalone bead's merge onto `main`, a batch's `merge --group` onto `main` and every
  top-level `bh work finish` keep today's local load, and per-molecule local load is unchanged
  until stage 2.
- **Host-coupled keys gain nothing yet.** `stateful` and `root-composition` fail on GitHub's
  runners today (`bh-q442v` E5f, E5g), and `architecture-contracts` reads live host config
  (E5c). They stay out of `accept_keys`; their remote verdicts are advisory, a remote red never
  blocks, and the key runs locally. They offload only after `bh-dv4eo` Recommendation 10's
  fixes.
- **Phase 2 starts cold.** Until the signed seed manifest of condition 9 exists, only cache
  `none` qualifies, so an accepted phase-2 run pays the cold setup (`bh-dv4eo` Recommendation 5
  and the cold figures of Recommendation 9).
- **Every signed verdict of a public repository is permanent public record**: the repository,
  workflow path and ref, commit, run id, trigger and runner environment (`bh-qpxui` E7, E12).
  Signing is opt-in and only on request (section 8). Private repositories sign through GitHub's
  instance, which has no transparency log (`bh-qpxui` E7), so the Tlog pin fails there. They are
  out of scope, and advisory until a separate pin set is verified.
- **New owned trust material.** A trusted root, a validator allow-list, fence mechanisms, a
  key allow-list, a cache-seed identity, a public key and runner allow-lists all need an owner.
  They are fleet config, and publishing fleet config is the operator's.
- **The validator becomes a reviewed surface.** A change to any file in the validator path set
  changes the digest, and accept mode refuses it until the operator allow-lists the new one.
- **Rollback is one setting.** `mode: off` (or `accept_at: []`, or `accept_keys: []`) returns
  to today's behavior byte for byte. Attested records stay on disk, ignored.
- **The advisory lane keeps working unchanged.** v1 verdicts still ingest as advisory records.

**2026-12-29:** [Amendment
PE](#amendment-pe-accepted-2026-12-29--a-verified-result-is-proof-at-every-gate) changes where a
local run is sure to exist (PE.4, PE.6).

## Operator decisions (decided 2026-12-13)

Decided by the operator with DECISION `bh-9isos` (GO, stage 1): **1 = option A (inert only)**;
**2 = all proposed departures accepted**, so the `dispatch` field stands and this ADR stands as
written. The routing ADR (`bh-c93ba`) records the same two decisions. The option tables are kept
for the record.

**1. Condition 13 enforcement in a hive that lands by PR or runs `work.validation: loose`**
(the routing ADR's OD1).
In both options `counts` is false for every remote entry in that hive, so no remote verdict
counts there and every key runs locally.

| Option | What happens when such a hive routes an `accept`-mode remote entry | Consequences |
|---|---|---|
| **A. Inert only** | `counts` false; that hive's `bh doctor` notes the entry as inert; the config loads | A change of `mode` never refuses a hive's config. The cost is quiet: an operator who sets `accept` expecting a saving in that hive sees it only in `bh doctor` |
| **B. Inert plus a per-hive refusal** | as A, and `problems()` on the hive's effective config refuses its routing, loudly, at load, in `bh doctor` and before any key runs | The misconfiguration cannot go unnoticed, but that hive's gates refuse while routing is enabled there. Because the trust section is global-only, one fleet edit that sets an entry to `accept` refuses routing in every `pr` or `loose` hive that routes it, until each such hive drops the entry from its `backends` list or disables routing |

**2. The routing schema's departures from the operator's draft** (the routing ADR's OD2:
`repository`,
`ref_prefix: refs/heads/validate/`, `shards`, an identifier `token_ref` key, the `.yaml`
workflow name, and the new `dispatch` field). They are the routing ADR's, in its deviations
table. This ADR depends on one of them only: `dispatch`, the field `counts` reads the dispatch
shape from (sections 2 and 8). If the operator keeps it, this ADR stands as written. If not,
the shape needs another source, through an amendment to sections 2, 6 and 8; until one exists,
`counts` has no shape to read, so every remote entry stays advisory, which fails closed.

## Proposed amendments to other beads (not applied)

No other bead is edited by this ADR. If the operator accepts it, these follow:

- **`bh-9isos`** (DECISION, the operator's): a GO would cover stage 1 only, meaning
  `gh-actions` phase 2 at `submit` and `merge`, after entry criterion GH1, `shadow` first. It
  should cite this ADR. Its value case should count the saving as this ADR states it: under
  `work.validation: relaxed`, the `submit` runs; a batch's `merge --group` into a container
  mostly reuses its submit verdict by exact tree, so it adds little; per-bead container merges
  run nothing locally under `relaxed`, so they add saving only under `conservative` (section 2,
  "Where the local load falls today").
- **`bh-c93ba`** (routing ADR, `validation-routing-adr.md`, read at `wt/bead/issue/bh-c93ba`
  `92ce38eea`; not edited here). This ADR adopts its amendments (a)-(e) in full and owns the
  four shared definitions the routing ADR imports: `landing_boundary` and its allow-list
  contract ("Terms"); the seam `counts(entry, key, boundary)` and
  `attest(entry, key, boundary, tree, cmd_hash, result)` (section 6, "The trust seam");
  unrouted trust names inert per hive, with only a name match of a different `type` refused
  (section 8); and `counts` true for every `local` entry, with the trust config, the section 2
  table and condition 13 bounding remote types only (sections 2 and 6). Its OD1 and OD2 are
  this ADR's "Operator decisions" 1 and 2. What the routing ADR still needs, against its text at
  `92ce38eea`, was a re-pin only: its header and its `bh-buazy` row cite this ADR at its final
  revision as "adopted", and its OD1 option A no longer claims this ADR reads "not a load-time
  refusal". Applied on acceptance, 2026-12-13.
- **Attested Green ADR**: the Decision 6 addendum that ships with this bead. A later edit,
  if the operator wants one, could reword the trust model's future-tense MAC as optional
  (section 10).
- **`bh-6wwwg3`** (isolation-runner port): emit a per-run fence proof (state, mechanism and the
  four checks) that `fence` in section 6 can record.
- **The `gitea-act` adapter replan** (from `bh-uf4cd`): the operator signing service is the
  trust root, and a runner-held key is advisory only. `bh-uf4cd` Recommendation 6's lab is
  prerequisite G2.
- **The advisory lane (`bh-ggzzgt` follow-up)**: write `remote-verdict-v2` (fence, `cmd_hash`,
  runner, cache, JUnit digests) even while advisory, so that shadow mode has evidence from day
  one.
- **The implementation molecule, on GO**: the GH1 run first; the v2 shard verdict and
  `remote-attestation-v1` schemas; the phase 2 signing workflow on `main`; the verifier port
  with keyless and pinned-key adapters; `landing_boundary` with its allow-list contract as
  tests (`main` versus `refs/heads/main` as target and as integration branch, `merge` onto a
  non-container ref, and a `None` target, each → `finish`); the real `counts` (true for every
  `local` entry) and `attest` (with the client's `tree` from the run's `RunRef`) of the trust
  seam; ingest into the attested store; the target-keyed boundary read filter, with the caller
  changes of section 6 ("The code gap this names": every caller passing an explicit
  `target_ref`, never derived from `main_gate`: `check`, `review` and `submit` their own
  branch, the standalone merge and the batch path their base, `bh work finish`, union and
  `postland` the base they land or validate on, and `target_ref` reaching the exact-tree reuse
  lookup); the `work.validation_trust` section with `accept_keys`, its global-only refusals,
  the per-hive type-match refusal, the doctor note for an inert trust name, and condition 13
  as the operator decides it; the shadow report; and, if phase 2 should run warm, the signed
  seed manifest of condition 9, under its own workflow identity. The route ledger
  cross-check of `producer.backend` is the routing molecule's (`bh-c93ba` implementation
  bead 3).

## What this ADR does not decide

- The GO/NO-GO on offload (`bh-9isos`), and the routing schema and router (`bh-c93ba`).
- Condition 13 enforcement in `pr` and `loose` hives, and the routing-schema departures: both
  are open operator decisions ("Operator decisions").
- `molecule` acceptance for nested epics (stage 2), which needs its own amendment and evidence.
- Opening `finish`, which would need a different argument than this ADR's (section 2).
- Trust roots for cross-host `hyperqueue` and `k8s-kueue` workers.
- Private repositories and GitHub Enterprise Server.
- Whether to build the local MAC at all (section 10: it is not a dependency).
- The exact validator path list and the file names of the new schemas, which belong to the
  implementation beads, within the rules of sections 4 and 6.

## Amendment S1B (accepted 2026-12-14) — stage 1b: an exact-tree `finish` onto `main`

**Date:** 2026-12-14 · **Status: Accepted 2026-12-14 by the operator (bead `bh-6l46wa.3`).**
Acceptance is the operator's, and the operator accepted it. This records the acceptance only; it
does not implement stage 1b, which is a separate molecule. · **Bead:** `bh-6l46wa.3` ·
**Molecule:** `bh-6l46wa` · **Amends:** "Terms" (one new column and two new `landing_boundary`
rows), section 2 (one new column in the acceptance table, and the "`finish` is never remote" bullet
narrowed to the `finish` column), section 6 ("Storage and reads", "The trust seam", and section
6b's `request.bead` row, which becomes part of the match at `finish-exact`), section 8 (the
`accept_at` refusal list, a `shadow_at` field and the staging list), section 11 (new edges), and
the "What this ADR does not decide" item "Opening `finish`". Every other rule of this ADR, and
every section 1 condition, stands as written and applies to the new column too.

This amendment is additive. It edits no text above; where it and the text above differ, this
amendment governs for stage 1b.

### Why

**The heavy local load is now `finish`.** Measured 2026-12-14 by the planner, from
`keyphase-cpu.csv`, a per-process CPU sample (`utc,comm,cpu_pct,procs,load1`) taken from 01:49Z
by `keyphase-sampler.sh`. Both files live on the factory host in the operator's handoff
directory, `/data/bees/beadhive/handoffs/speed-2026-12-09/`, not in this repository. Each
top-level `bh work finish` spends about 8 minutes with about 13 of the factory's 32 cores
on its molecule keys, which are `stateful` and `root-composition`. Under the `fast` gate profile
of 2026-12-12, almost all of the heavy local validation is that run. Stage 1 cannot touch it:
section 2 puts every validation whose target is the integration branch in the `finish` column,
and that column never accepts. Section 2 also says that opening it "would need a different
argument, not more evidence for this one". This amendment proposes that argument for one
operation only: the top-level finish, landing a tree the remote run validated byte for byte.

**What stage 1 leaves.** Stage 1 saves the `submit` runs, and a batch's `merge --group` into a
container where exact-tree reuse misses (section 2, "Where the local load falls today"). A
molecule's members are checked again by its finish, locally, under the merge slot
(`work_merge.py:763-767` on this tree), and that is the run this amendment targets.

**An honest limit before anything else.** The two keys that make up the finish load are the
two that condition 12 holds out of `accept_keys` today, for open host couplings on the runner
(`bh-q442v` E5f, E5g; rows 6-12 of its table). Until those are fixed, `stateful` and
`root-composition` run locally at finish whatever this amendment says, and stage 1b saves
nothing. The fixes are `bh-dv4eo` Recommendation 10. This amendment is worth accepting only
together with them, and its shadow bar (below) cannot be met for a key that still fails on the
runner.

### Terms added

- **P**: the integration branch's tip when the finish builds its candidate.
- **C**: the container tip, `wt/bead/epic/<epic>`, that the finish lands.
- **M**: the **finish candidate**, the `--no-ff` merge commit of C onto P (first parent P,
  second parent C, message `chore(merge): molecule <epic>`), built and signed exactly as
  today's land builds it (`merge_no_ff`, `worktree_merge.py:105`), but not yet on the
  integration branch. **T_M** is its tree.
- **`finish-exact`**: a new seventh column. It holds exactly one operation: a top-level
  epic's `bh work finish` onto the integration branch, on the local land path, when the caller
  validates T_M and will land M itself. Every other operation whose target is the integration
  branch stays in `finish`: a standalone bead's merge onto `main`, a batch's `merge --group`
  onto `main`, union and `postland` on `main`, `push-main` and `release`, the audited bypass,
  and a finish that does not take the exact-tree path.

### Options

**A. `finish` stays local** (the Accepted text). Safe, and it keeps the factory's largest
validation load local. *Kept as the default and as the rollback.*

**B. Open the whole `finish` column.** *Rejected.* The column holds operations whose tree no
remote run has seen (union and `postland` on `main`), a standalone bead's merge whose run comes
after its land (`_postland_bead_rc`), and `push-main` and `release`, the gates before `main`
leaves the factory. Opening them removes the last local run before publication.

**2026-12-29:** reopened and accepted with a bar by [Amendment
PE](#amendment-pe-accepted-2026-12-29--a-verified-result-is-proof-at-every-gate) (PE.4, PE.5).

**C. Accept an attestation of the container tip C at finish.** *Rejected.* C is not what lands.
When `main` moved after the container's last refresh, the land writes T_M, a tree no run has
seen, and today's `postland` stale arm then validates T_M locally under the slot
(`work_merge.py:417`). Accepting C's verdict would either keep that local run, which saves
little, or make the post-land run remote too, which section 2 refuses for `postland`.

**D. An exact-tree column: attest T_M, then land M itself.** *Chosen.* The remote run validates
the exact merge commit that will land, and the land is a fast-forward to that commit, refused
if `main` moved. The tree that reaches `main` is the tree that was validated, by construction.

**E. Run less at finish.** Narrower selection (impact-scoped keys, carries) is a separate
lever. It is complementary, not an alternative: it reduces what finish runs, wherever it runs.

Within D, **where the round trip sits** is a sub-option:

- **R1. Under the merge slot.** `main` cannot move through `bh` while the slot is held, so the
  candidate almost never goes stale. The slot is held for the remote wall, about 8.5-11 minutes
  cold (`bh-dv4eo` Recommendation 9: `stateful` at 4 shards ~460 s per job cold, a `collect`
  job ~180-215 s estimated), instead of today's ~8 minutes local.
- **R2. Before the slot.** *Chosen.* The slot is held for seconds: the check that `main` is
  still P, the re-verification at use and the fast-forward. The cost is that `main` can move
  during the remote wait, which makes the candidate stale (the fallback below).

### Decision (accepted)

#### 1b.1 The column and the boundary function

`landing_boundary` gains one keyword-only argument, `candidate` (the commit id of M, or `None`;
default `None`). Every existing caller passes nothing and gets exactly today's answer. Two rows
are added **before** row 2 ("the target equals the integration branch → `finish`"):

| # | Input | Column |
|---|---|---|
| 1a | `candidate` is a 40 or 64 hex object id, phase is `molecule`, and the normalised target equals the normalised integration branch | `finish-exact` |
| 1b | `candidate` is anything other than `None` in any other case: another phase, another target, or a value that is not an object id | `finish` |

Rows 1 (no target, or one that cannot be established) and 2-7 are unchanged. A nested epic's
finish into its parent container passes no candidate and stays `molecule` (stage 2). The column
is still the target's, never the phase string's alone, and never derived from `main_gate`.

The function cannot see whether the caller will really land M. That is the executor's
invariant, with its own tests (1b.3): the finish path passes `candidate` only when it validates
T_M and lands M by a fast-forward from P.

#### 1b.2 When a `finish-exact` attestation counts

A remote verdict counts at `finish-exact` only if **every condition of section 1 holds at
column `finish-exact`**, unchanged, and these hold as well:

- **F1. The candidate, not only the tree.** The signed attestation's `candidate.commit` equals
  M and its `candidate.tree` equals T_M, both computed from local git when the finish built M
  (the run's `RunRef`), never read from the verdict. `request.bead` equals the epic: at this
  column it is part of the match, not informational (section 6b). The route ledger entry for
  the run has boundary `finish-exact`, names M, P and C, and has purpose `gate`. A run
  dispatched while `finish-exact` is in `shadow_at` has purpose `shadow` instead, and is
  evaluated as 1b.3 "In `shadow`" says. A `shadow` entry never counts, even if `finish-exact`
  moved to `accept_at` while its run was in flight.
- **F2. No reuse into or out of the column.** An attestation recorded at `submit` or `merge`
  never counts at `finish-exact`, even for an equal tree. A `finish-exact` attestation never
  counts at any other column. Neither exact-tree reuse nor a carry moves a verdict into or out
  of `finish-exact`. Each finish dispatches its own run for its own M.
  **2026-12-29:** F2 is struck by [Amendment
  PE](#amendment-pe-accepted-2026-12-29--a-verified-result-is-proof-at-every-gate) (PE.2); in step 1
  only a sharing `submit` or `merge` read crosses it.
- **F3. The same entry, the same pins, the same validator allow-list.** No new trust material
  is introduced. The entry is the one stage 1 uses; its pins (section 5: trusted root,
  repository id, exact identity, issuer, source ref, trigger) are unchanged; the validator
  digest is in the same `validator_digests` allow-list, with its commit reachable from the
  local integration branch (section 4). A stage-1b-only pin set, or a wider identity, is
  refused.
- **F4. Every selected key is covered.** Every key the `molecule` profile selects for T_M is
  either accepted for T_M by this rule, or run locally on T_M before the land. No key is
  skipped because a remote run was dispatched.
- **F5. The local land path, under `relaxed`.** The hive lands locally (`work.landing:
  local`), the land is not a shared land (`work_shared_land.active` is false), and the hive's
  effective `work.validation` is `relaxed`. Condition 13 already covers `pr` and `loose`. A
  `conservative` hive always runs `postland` on the landed tip (`work_merge.py:417`), whose
  column is `finish`, so it would re-run every accepted key locally and save nothing: the
  executor builds no candidate there. A
  shared land needs a compare-and-swap on the shared remote too, which this amendment does not
  design.
- **F6. Stage 1's prerequisites.** GH1 (section 8), the admission identity-lock follow-up, and a
  real fence proof, since every shard verdict says `unfenced` until one is written
  (`.github/workflows/validate-dispatch.yml`, header comment; section 7).
  *Note 2026-12-15:* of these, the admission identity-lock follow-up is met by `bh-nzyd59`.
  GH1 and the fence proof are unchanged by this note.

#### 1b.3 Exact-tree mechanics

The finish runs in this order. Steps 1-5 hold no merge slot; steps 6-9 hold it.

1. **Preflight, unchanged.** Today's guards run as they do now: every child closed, the land
   base, the container refresh guard, the workspace check, the history policy, signed history,
   and the advisory preflight lines (`work_merge.py:627-701`).
2. **Build M.** Read P, the integration branch's tip. In a scratch worktree detached at P
   (never the main clone's checked-out `main`), merge C with today's land command: `--no-ff`,
   rerere disabled, the agent identity and signing (`worktree_merge.py:105-147`). `merge_no_ff`
   itself cannot be called for this: it runs in the clone that has the base checked out,
   refuses a dirty clone and checks the base out first (`worktree_merge.py:117-126`). Step 2
   needs a scratch-build variant that shares the merge command (the `-c` settings, identity,
   signing and message) with `merge_no_ff`, so the two cannot drift; S5 measures that they
   agree. A conflict follows today's conflict path: abort, bounce the epic with the paths,
   nothing landed. Record M, T_M, P and C.
3. **Push M as the candidate.** Push the wrapper commit W over M to
   `refs/heads/validate/<epic>-<short-sha>`, exactly as a stage 1 candidate is pushed, and
   dispatch the phase-2 workflow on `main` with `sha` = M, `bead` = the epic and `sign` true.
   Open the route ledger entry (F1). The request names every key the `molecule` profile
   selects for T_M that the entry's `accepts.keys` admits, not only the keys in `accept_keys`,
   so that keys not yet accepted still collect evidence (S4). Those keys still run locally
   (step 4). In `accept`, M's ledger entry has purpose `gate`, and these evidence keys ride in
   that gate run. Their results are not passed to `attest`. At return time (step 5) they are
   recorded through the seam's shadow evaluation (1b.3, "In `shadow`"), and they skip routing
   ADR D4's re-route, because they already run locally in step 4.

   **The dispatch group.** The workflow's concurrency group was `bh-validate-dispatch-<bead>`
   when this amendment was written (it is now
   `bh-validate-dispatch-<purpose>-<backend>-<bead>`, bh-gbbdbz, so a gate and a shadow
   never share a group) with `cancel-in-progress: true`
   (`.github/workflows/validate-dispatch.yml:66-69`), so any
   later dispatch with `bead` = the epic cancels M's run. This amendment therefore adds a
   **shadow-suppression rule** with an explicit scope. It applies to a bead only while both of
   these hold:

   - the route ledger still holds an entry for that bead, open or released, whose boundary is
     `finish-exact`, on a `main-with-input` routing entry; and
   - `finish-exact` is in the `shadow_at` or `accept_at` of the trust entry for that routing
     entry.

   While the rule applies, no advisory shadow is dispatched for that bead. Outside that scope
   nothing changes. With `finish-exact` in neither list, no ledger entry has that boundary, so
   the rule never fires and every dispatch, stage 1's included, is exactly today's. A resubmit's
   advisory shadow still supersedes an older run for the same bead, as `bh-dv4eo`
   Recommendation 2 and routing ADR D4 intend, and 1b.8's byte-for-byte rollback holds.
   Removing `finish-exact` from both lists lifts the rule at once, even for an entry still in
   the ledger. A later dispatch may then cancel that run, which loses one shadow's evidence and
   nothing else. Extending the rule to stage 1 is a matter for the bead that "Open issues"
   suggests, not for this amendment.

   The dispatches the rule stops are the router's advisory shadows (`advisory_shadow`, default
   true) of the finish's own gate jobs: the step 4 keys, the local finish on C in `shadow`, and
   the `postland` run of the fallback. Each is at column `finish`, or is a key `finish-exact`
   does not count, so trust stops the remote entry and the router names it as the shadow.
   Suppressing them loses little: M's run already sends T_M's keys to the same entry, and such
   a shadow would either repeat that run (when T_C equals T_M) or cancel it. The check reads
   the host-wide ledger, so it holds across processes. A second `bh work finish` of the same
   epic while M's entry is still in the ledger finds it, builds no candidate, and runs today's
   local finish with its shadow suppressed. M keeps `bead` = the epic, because F1 matches
   `request.bead`. A distinct `bead` value would avoid the group, but F1 would then have to
   match a derived name, and the plan check would have to accept it.
4. **Run the other keys locally, on T_M, meanwhile.** Keys the entry does not take as a gate job
   at `finish-exact` (outside `accept_keys`, or skipped by the router) run locally from a clean
   checkout of M, overlapping the remote wait, as routing ADR D4's executor already overlaps
   remote and local keys.
5. **Wait for the result.** Poll within the entry's `timeout`. A remote red, an unknown result,
   or an `Advisory` answer from `attest` re-routes that key to a `local` entry on T_M (routing
   ADR D7). `attest` runs at return time with boundary `finish-exact` and `tree` = T_M. This
   covers the keys in `accept_keys` only. The evidence keys of step 3 are recorded through the
   shadow evaluation and never re-routed.
6. **Take the merge slot, then check nothing moved.** The integration branch's tip must still
   be P, and the container tip must still be C. If either moved, the candidate is stale: M is
   not landed, and its attestation is never used for any other tree. What happens next is the
   fallback below.
7. **Re-verify at use.** Under the slot, every accepted attestation is re-verified offline
   from its retained bundle, with the pins and allow-lists re-read from config and the TTL
   re-checked (section 5), and `counts` is re-checked at `finish-exact`. Every locally run key
   is read back as an exact-tree verdict for T_M. Any failure is a fallback, not a land.
8. **Land M itself, by compare-and-swap.** Under the slot, after step 6's check, in this order:

   - **Precondition: the clone has `main` checked out.** The tree update runs in the worktree
     that `clone_for_branch(entry, main)` returns (`worktree.py:726-749`): the linked worktree
     that has `main` checked out, else the hive's main clone. That fallback may be on another
     branch. `merge_no_ff` handles this by checking the base out itself
     (`worktree_merge.py:121-126`). The finish's preflight does not: its workspace check,
     `merge_workspace_issue` (`work_merge.py:651-653`), looks only for a dirty clone and for
     untracked paths that collide with the incoming merge, never at which branch is checked
     out. So step 8 confirms that `HEAD` in that clone is `refs/heads/main`
     (`git symbolic-ref HEAD`). If it is not, step 8 checks `main` out there first, as
     `merge_no_ff` does, while `main` is still P, and re-confirms. A refused checkout lands
     nothing (the fallback). Without this precondition, the two-tree read below would rewrite
     the working tree of whatever branch that clone has checked out.
   - **The swap.** Move the integration branch from P to M with
     `git update-ref refs/heads/main M P`, which refuses unless the branch is still P. That
     closes the gap between step 6's read and the write, even against a writer outside `bh`. A
     refused compare-and-swap lands nothing (the fallback).
   - **The tree update.** In the same clone, run `git update-index -q --refresh`, then bring
     the index and working tree from P to M with a two-tree read (`git read-tree -m -u P M`).
     The refresh comes first so that stale stat data in the index cannot make the read refuse
     a clean file as not up to date. The read refuses rather than overwrite local changes, and
     step 1's workspace check already requires a clean clone. A refused tree update after the
     swap is loud: the ref is at M, and the clone's working tree needs a checkout of M.

   No second merge is computed, so the commit that lands is M and the tree that lands is T_M,
   the attested tree.
9. **After the land, skip the `postland` stale arm.** Today's arm does not stay quiet by
   itself. `stale` is `base_of(C, main) != P` (`work_merge.py:774`), and `base_of` is
   `git merge-base` (`worktree_git.py:376-383`). It is therefore true whenever the container is
   behind `main`, which is exactly when T_M differs from T_C. The exact-tree path skips the
   arm by an explicit executor rule, because the landed tree is T_M, which step 7 confirmed.
   Its accepted keys hold verified `finish-exact` attestations for T_M, and its other keys hold
   exact-tree local verdicts for T_M from step 4. Keeping the call would save nothing. Its
   column is `finish`, and F2 keeps the `finish-exact` attestations out of it, so the arm would
   re-run every accepted key locally on T_M: the run this amendment removes. Bookkeeping then
   runs exactly as today: the merge-commit record, container pairing, the epic's close,
   milestones, origin reports, the seat teardown, the branch delete, backfill and the durable
   push (`work_merge.py:779-808`).

**The fallback when `main` or the container moved** (step 6), or when step 7 fails: today's
local finish, unchanged and still under the slot. It validates C, merges with `merge_no_ff`,
and runs the `postland` stale arm when `main` moved. No remote verdict plays a part in it,
because it passes no candidate and its column is `finish`. The fallback is never worse than
today; it costs today's local run plus the wasted remote run. Whether the finish instead exits
with nothing landed (exit 75, "`main` moved; re-run finish") is open decision 4.

**In `shadow`** (`finish-exact` in `shadow_at`), the local side of the finish stays exactly
today's: it validates C under the slot, lands with `merge_no_ff`, and runs `postland` as today,
stale arm included. Steps 2 and 3 run as well; steps 4-8 do not. The plumbing:

- **Ledger purpose `shadow`.** The M run's route ledger entry has purpose `shadow`, boundary
  `finish-exact`, and names M, P and C (F1).
- **The finish does not wait.** It dispatches M, then runs today's finish and exits, usually
  before the remote run ends (8.5-11 minutes cold, R1 above). Nothing local waits on the
  shadow, so it changes nothing local, as open decision 1 says.
- **The run survives the finish.** `RouteLedger.reclaim` cancels a dead owner's run only when
  its purpose is `gate`; a `shadow` entry is left to finish, then polled and handed to
  `ingest` (`route_ledger.py`, `reclaim` and `_reclaim_one`, on the container tip `ffb413a42`).
  An M run opened as `gate` would be cancelled at the next orphan pass after the finish exits,
  which is why the shadow is not a gate run that nobody waits for.
- **F1 and every other check are evaluated at ingest.** `attest_checked` consults only the
  `gate` entry, by design: a shadow never feeds the gate. So the shadow is not evaluated
  through it. The ingest of a `finish-exact` shadow entry instead runs the seam's full check
  list at `finish-exact`, through a shadow evaluation that records each check's result and
  returns no decision. The list is section 1's conditions, the pins, the validator digest, the
  fence, identity (the producer cross-check against this entry) and F1-F3. F1 reads M, T_M and
  the bead from the ledger entry, which the finish wrote when it built M, never from the
  verdict, and requires purpose `shadow`. The same evaluation records the evidence keys of an
  `accept`-mode M run (step 3), whose entry has purpose `gate`; for those keys F1 requires
  purpose `gate`, and the finish calls the evaluation at return time instead of `attest`. The
  TTL is checked as of the run's completion, since no use follows; the lag between completion
  and ingest is recorded beside it, not counted as a verification failure (S7).
- **The comparison is the report's.** The shadow report (`bh-dc5ova`) pairs the remote verdict
  for (T_M, key, `cmd_hash`) with the local verdict for the same triple, for each key both
  select, whenever both exist. That local verdict comes from the pre-land run when T_C equals
  T_M, and from the `postland` run otherwise. Only executed local runs pair (S4). The `postland`
  run of a stale finish carries most keys from the validated pre-land tree of C
  (`work_merge.py:417-441`, the key model's moved-base carry). So a finish whose container was
  behind `main` yields few executed pairs. Most `finish-exact` pairs will come from finishes
  whose container already contained P.
- **The dispatch group.** As in step 3, and within that rule's scope: while M's `shadow` entry
  is still in the ledger, open or released, and `finish-exact` is in `shadow_at`, the finish's
  own advisory shadows for the epic are suppressed, so neither run cancels the other.

Shadow also records whether the tree today's land wrote equals T_M. That is how shadow tests
that step 2 reproduces the land (S5).

#### 1b.4 What stays local

- **Bookkeeping**: everything in 1b.3 step 9, and the merge slot itself.
- **The conventions checks**: the history policy, conventional subjects, signed history, the
  child-completion guard, the container refresh guard and the workspace check (step 1). They
  are not validation keys and never route.
- **The staleness backstop**: the tip check of step 6, the compare-and-swap of step 8, and in
  the fallback the `postland` stale arm. All of them run locally, under the slot.
- **Every key not accepted at `finish-exact`**: today `stateful`, `root-composition` and
  `architecture-contracts` (condition 12), every key in a `conservative`, `pr`, `loose` or
  shared-land hive, and every key whose remote result is red, unknown or advisory.
- **`push-main` and `release`.** They stay in `finish`, select every key (`all`) in this
  fleet's profiles, and never accept. They are the local backstop before `main` leaves the
  factory (1b.7).
- **The audited bypass**: unchanged. It passes no candidate and consults no attested store.

#### 1b.5 What `union` and `postland` remain

Unchanged. Both stay out of `accept_at` and are refused there (section 8). On a container they
are their own columns; on `main` they are `finish`, never `finish-exact`, because only a
`molecule` validation that passes a candidate reaches row 1a. Each still validates a tree no
remote run has seen, under the merge slot. The exact-tree path skips the `postland` stale arm
by an explicit rule (1b.3 step 9). The arm would otherwise fire whenever the container is
behind `main` (`work_merge.py:774`). Skipping it is safe because the landed tree is T_M, the
tree step 7 verified, and step 6 with step 8's compare-and-swap ensures nothing else lands.
The fallback and the shadow keep today's `postland` stale arm. The finish onto `main` does not
use the union tier: a conflicting land aborts and bounces (`merge_container`,
`work_merge.py:729-761`).

#### 1b.6 Shadow first, then a bar with numbers

A per-column shadow is needed, because `mode` is per entry: once stage 1 is in `accept` at
`submit`, the entry's `mode` cannot also say "shadow" for `finish-exact`. So the trust entry
gains `shadow_at`: columns at which verdicts are verified and recorded with every check's
result, and never count, under `mode: shadow` or `mode: accept`. `shadow_at` and `accept_at`
are disjoint. Under `mode: shadow`, `accept_at` columns behave as `shadow_at`, as today.

`finish-exact` goes into `shadow_at` first. It may move to `accept_at` only when **all** of the
following hold, read from the shadow report (implementation delta for `bh-dc5ova`):

| # | Bar | Number |
|---|---|---|
| S1 | Stage 1 in `accept` at `submit` first | at least 14 days, with zero contradicted greens |
| S2 | Completed `finish-exact` shadows | at least 20 top-level finishes in a row, each with a completed remote run for its M. A finish without one (stale candidate, capacity, lost run) neither counts nor resets. A contradicted green resets the count to 0 |
| S3 | Contradicted greens | **zero**, at `finish-exact` and across every stage 1 shadow and accept record for the keys to be accepted. A contradicted green is a remote verdict that passed every check but the mode, where the local **executed** run for the same (tree, key, `cmd_hash`) is red. A flaky local test still counts; the flake is fixed, not retried away. Each one needs a root-cause bead closed before counting restarts |
| S4 | Agreeing pairs per key to be listed in `accept_keys` | at least 100 across stage 1 and stage 1b, of which at least 20 at `finish-exact`. Carried local verdicts do not count; only executed runs do |
| S5 | Exact-tree reproduction | in 20 of 20 shadow finishes where `main` had not moved, the tree today's land wrote equals T_M. One mismatch stops the bar: step 2 is not the land's machinery |
| S6 | False reds (remote red, local green) per key | at most 1 in 20 at `finish-exact`, and at most 5% overall. A key above that stays out of `accept_keys`: it has an open host coupling and would save nothing |
| S7 | Verification health | at most 10% of completed `finish-exact` runs advisory for a check failure (signature, pin, fence, TTL, identity), and no identity refusal left unexplained |
| S8 | Rehearsal of the accept path | at least 3 end-to-end runs on a scratch hive: build M, land it by fast-forward, one forced moved-`main` fallback, and one refused re-verification at use, each with its outcome recorded on the implementation bead |

**What the numbers buy.** Zero failures in 20 trials bounds the failure rate only at about 15%
(95% upper bound, the rule of three). That is why S2 is a smoke bar for the mechanics, and S4's
100 pairs per key, about 3% at 95%, is the agreement bar. Neither proves the absence of a
validator flaw that is common to both stages, which is why the residual risk (1b.7) stays even
when the bar is met.

**Informational, not a bar.** The report also shows the remote candidate-to-verdict wall (p50,
p90) and the share of finishes whose candidate went stale. If p90 is above 15 minutes or more
than 25% of candidates go stale, R1 (the round trip under the slot) is worth reconsidering.

#### 1b.7 Residual risk, stated plainly

**With `finish-exact` in `accept_at`, the final gate before `main` trusts a remote verdict.**
For every key the entry accepts, no local process runs that key on the landed tree before it
is on `main`. The verdict is a signed record of a run on a GitHub-hosted runner the factory does
not control, whose pass or fail the candidate's own code decided (`bh-qpxui` E10 row 2), under
a validator `main` allow-listed. Section 2's argument, that a local run precedes every land
that is kept, stops holding for those keys. This amendment does not restore it; it replaces it
with a narrower one:

- **The bytes are the bytes.** The landed tree is the attested tree, by the compare-and-swap
  fast-forward of step 8 and the tip check of step 6. No merge happens after the verdict.
- **A local gate still precedes publication.** `push-main` and `release` stay local and run
  every key. A remote false green can reach local `main`, and every container refreshed from it
  and every finish built on it, but not the published `main`, as long as the push gate stays
  local. When `main` is held unpushed between releases, that window can be long, and many lands
  can build on a bad tree before the push gate sees it. Recovery is a revert bubble or a fix
  forward, and bisecting falls on whoever finds it.
- **The two stages are not independent.** Stage 1 and stage 1b run the same validator, with
  the same digest, on the same runner type. A systematic flaw, such as a key that passes
  vacuously on the runner or a host coupling that hides a failure, passes both. Stage 1's safety
  argument relied on the local finish being an independent run; under stage 1b, for the
  accepted keys, it is not.

The operator accepts this residual by accepting the amendment, and then again, key by key, by
listing each key in `accept_keys` once its S4 count is met.

#### 1b.8 Rollback

Remove `finish-exact` from `accept_at` (or `shadow_at`). The finish then passes no candidate,
its column is `finish`, and it behaves exactly as today, byte for byte, with no stage 1 setting
touched. Stage 1 stays as configured. Attested records at `finish-exact` stay on disk, ignored,
as section 8 already says of every rollback. `mode: off` still rolls back everything at once.

**Order.** Roll back in the reverse of the staging order: remove `finish-exact` first, then, if
needed, stage 1's `submit` and `merge`. The last gate to trust is the first to stop. Under open
decision 6 the config refuses the other order, because `finish-exact` in `accept_at` requires
`submit` there too. A rollback that should stop both at once uses `mode: off`. A finish
already waiting when the setting is removed re-checks `counts` under the slot (1b.3 step 7),
finds the column no longer accepted, and falls back to today's local finish.

### Failure modes

| Edge | Outcome |
|---|---|
| `main` moved between step 2 and step 6 | M is not landed; its attestation is never used for another tree; the fallback runs today's local finish (or exits 75 under open decision 4) |
| The container tip moved between step 2 and step 6 | as above |
| The clone `clone_for_branch` returns for `main` has another branch checked out | step 8 checks `main` out there first, as `merge_no_ff` does, and re-confirms `HEAD`; a refused checkout lands nothing (the fallback). The tree update never runs on another branch's working tree |
| The compare-and-swap of step 8 is refused (the tip changed after the check, even by a writer outside `bh`) | nothing landed; fallback |
| The main clone's tree update after the swap is refused | loud: the ref is at M, the land stands, and the clone needs a checkout of M; never a silent half-land |
| The container was behind `main`, so today's `stale` is true | on the exact-tree path the `postland` stale arm is skipped (1b.3 step 9): T_M is the validated tree. The fallback and the shadow run the arm as today |
| Any other dispatch for the epic while M's run is open (the finish's own advisory shadows, a second finish of the same epic) | the per-bead concurrency group would cancel the earlier run; within the scope of 1b.3 step 3 (a `finish-exact` ledger entry for the bead, open or released, and `finish-exact` in `shadow_at` or `accept_at`), no shadow is dispatched for the bead, and a second finish builds no candidate |
| A dispatch for a bead with no `finish-exact` ledger entry, or with `finish-exact` in neither list | the shadow-suppression rule does not apply; the dispatch is exactly today's, including a resubmit's shadow that supersedes an older run (1b.3 step 3) |
| The finish exits before M's shadow run ends | expected in `shadow`: the `shadow` entry survives the orphan pass and is ingested when terminal (1b.3, "In `shadow`") |
| Step 2 conflicts | today's conflict path: abort, bounce with the paths, nothing landed |
| Step 2's tree differs from what `merge_no_ff` would write on the same inputs | prevented by building M with the land's own command; S5 measures it in shadow; a mismatch blocks `accept` |
| Push or dispatch fails (step 3) | pre-execution `75` (routing ADR D7): the keys run locally on T_M; the land still uses M if nothing moved |
| Run lost, timed out, cancelled or unreconciled (step 5) | post-execution `75`: re-routed to a `local` entry on T_M, every remote excluded |
| A remote red | never blocks; the key runs locally on T_M (section 1, "Green only"). Under [Amendment RR](#amendment-rr-proposed-2026-12-22--the-remote-red-policy-on_remote_red) (proposed, not accepted), `on_remote_red: fail` would stop the finish on a decided red, and M would not land |
| `attest` answers advisory: signature, pins, validator digest not allow-listed, fence, TTL, identity, a key outside `accept_keys`, a column outside `accept_at` | the key runs locally on T_M before the land |
| The attestation names another commit or tree than M and T_M, or came from a `submit` or `merge` dispatch | F1, F2: advisory; never counts at `finish-exact` |
| The attestation expires between its return and the land | step 7 re-checks the TTL under the slot: advisory; fallback |
| The operator removes a pin or a digest from the allow-list while a finish waits | step 7 re-reads config under the slot: advisory; fallback |
| The finish process dies after step 3 | the route ledger keeps the `RunRef`; the next orphan pass cancels a `gate` run (routing ADR failure row 18) or, in `shadow`, lets the `shadow` run finish and ingests it; nothing landed; the validate ref is pruned as usual |
| A caller passes a candidate with another phase or target | row 1b: `finish`; nothing is accepted |
| A `conservative`, `pr`, `loose` or shared-land hive | no candidate is built; `finish` column; today's local finish (F5, condition 13) |
| A nested epic's finish into a container | no candidate; `molecule` column; stage 2, unchanged |
| The audited bypass at finish | unchanged: no candidate, no attested store consulted |
| The account's 20 concurrent jobs are taken by `submit` runs | the entry is at capacity and skipped (routing ADR D6): the keys run locally, today's cost |
| Pushing M publishes unpushed `main` history under `validate/`, and signing enters M's and T_M's ids in Rekor | the same as every stage 1 candidate, which already carries `main`'s ancestry. Signing is on request only (section 8). Stated, not mitigated |
| A remote false green at `finish-exact` | lands on local `main`; caught by the local `push-main` or `release` gate, or by a later local run on a descendant tree; recovered by a revert or a fix forward (1b.7) |

### Consequences

- **Local load at finish falls only for accepted keys.** Until `bh-q442v` rows 6-12 are fixed,
  that is none of the finish load (`stateful`, `root-composition`). After the fixes, each
  accepted finish moves about 8 minutes of about 13 cores off the factory.
- **The merge slot is held for seconds on the exact-tree path**, not for the length of the
  validation. Stale candidates fall back to today's slot hold.
- **Finish latency may rise.** A cold phase-2 run of the molecule keys takes about 8.5-11
  minutes against about 8 minutes locally (`bh-dv4eo` Recommendation 9; only cache `none`
  qualifies until condition 9's seed manifest exists). Stage 1b trades finish wall time for
  factory cores and slot time.
- **More public record.** Every finish candidate signed in shadow or accept is a permanent
  public Rekor entry (`bh-qpxui` E7).
- **One more column everywhere a column is listed**: `landing_boundary`, the seam's table, the
  config's column sets, the router's reachable columns and the shadow report.

### Implementation deltas, per `bh-6l46wa` bead

No code is written by this amendment. If the operator accepts it, `/bh:replan bh-6l46wa`
applies these: as edits to open beads, and as follow-up beads for the closed ones.

| Bead | State | Delta |
|---|---|---|
| `bh-enme9i` (shared contracts: `landing_boundary`, the seam protocol) | closed | **Follow-up bead.** `Column` and `COLUMNS` gain `finish-exact` (`modules/work/domain/landing_boundary.py`). `landing_boundary` gains the keyword-only `candidate=None` and rows 1a and 1b, before row 2. Tests: every existing row unchanged with no candidate; row 1a; row 1b for another phase, a container target, a bead branch target, `None`, and a value that is not an object id; `main` versus `refs/heads/main` under row 1a |
| `bh-nr83ti` (config: `ValidationTrustConfig`) | closed | **Follow-up bead.** **The `accept_at` column set:** `TRUST_ACCEPT_COLUMNS` becomes `("submit", "merge", "finish-exact")` and `LANDING_COLUMNS` gains `finish-exact` (`modules/config/contracts.py:1384-1386`); `finish` itself stays refused, and the refusal message names `finish-exact` as the only main-bound column. A new `shadow_at` field (subset of the same set, disjoint from `accept_at`). If open decision 6 is taken, `problems()` refuses `finish-exact` in `accept_at` unless `submit` is there too. If open decision 4 picks a setting, its field. Regenerate the config schema and its docs |
| `bh-or2t1w` (the pure router) | closed | **Follow-up bead.** `reachable_columns("molecule")` enumerates targets with and without a candidate, so it gains `finish-exact`. The function filters through a hard-coded column order tuple (`("submit", "merge", "molecule", "union", "postland", "finish")`, `modules/work/application/validation_routing.py:279`), so `finish-exact` must be added there too, or the new column is silently dropped. `static_problems` then needs a counting entry there, which every `local` entry is. Tests for the new reachable set, including one that fails if a `Column` value is missing from the order tuple |
| `bh-1f99cy` (the real trust seam) | open | **Edit.** **The seam's boundary table:** `counts` gains the `finish-exact` cell, true only for `gh-actions` with `dispatch_shape: main-with-input`, `mode: accept`, `finish-exact` in `accept_at` (not in `shadow_at`), the key in `accept_keys`, condition 13, and F5 for the calling hive. `attest` at `finish-exact` adds F1 (`candidate.commit` equals the `RunRef` commit M, `request.bead` is the epic, the ledger entry's boundary is `finish-exact` and its purpose `gate`). The read filter enforces F2: no exact-tree reuse or carry into or out of `finish-exact`. **A shadow evaluation** for `shadow_at`: the same check list, F1 with purpose `shadow`, the TTL as of the run's completion, called from `ingest` for a `finish-exact` shadow entry, and from the finish at return time for the evidence keys of an `accept`-mode M run (F1 then requires purpose `gate`), recording every check's result and returning no decision (1b.3 step 3 and "In `shadow`"). Each F condition broken in a test leaves the verdict advisory, and the shadow evaluation records it as failed |
| `bh-b311ps` (route ledger) | closed (landed on the container, `ffb413a42`) | **Follow-up bead.** `LedgerEntry` today records the `RunRef`, type, purpose, owner, keys and jobs, and no boundary; its job id is `<bead>-<W12>-<purpose>`. It gains `boundary` and, for `finish-exact`, M, P and C, serialised and read back. A query for the entries still in the ledger for a bead, open or released, with boundary `finish-exact`, on a `main-with-input` routing entry, for the scoped shadow-suppression rule (1b.3 step 3). `reclaim` is unchanged: it already cancels a dead owner's `gate` run and leaves a `shadow` run to finish and be ingested, which is what both modes need. `ingest` routes a `finish-exact` shadow entry to the seam's shadow evaluation. `attest_checked` is unchanged (gate entries only). Tests: the new fields round-trip; an old entry without them still reads; a dead owner's `finish-exact` gate run is cancelled and its shadow run is not |
| `bh-71xzhx` (the executor) | open | **Edit. The executor's finish path:** 1b.3 steps 2-9 and the fallback, behind `finish-exact` being in `accept_at` or `shadow_at`. **Step 2** needs a scratch-build variant of `merge_no_ff`, which today checks the base out in the clone that holds it and refuses a dirty clone (`worktree_merge.py:117-126`). The variant runs the shared merge command in a scratch worktree detached at P. **Step 8** first finds the clone `clone_for_branch(entry, main)` returns, confirms its `HEAD` is `refs/heads/main` and checks `main` out there if not (the finish preflight, `work_merge.py:651-653`, checks only for a dirty clone and colliding paths). Then a compare-and-swap, `git update-ref refs/heads/main M P`, then `git update-index -q --refresh` and `git read-tree -m -u P M` in that clone; it is not a `--ff-only` merge. **Step 9** skips the `postland` stale arm on the exact-tree path, an explicit rule, since `stale` (`work_merge.py:774`) is true whenever the container is behind `main`. **The shadow-suppression rule** of step 3, scoped: no advisory shadow for a bead while the ledger holds an entry for it, open or released, with boundary `finish-exact` on a `main-with-input` routing entry, and `finish-exact` is in `shadow_at` or `accept_at`, and at no other time. **The evidence keys** of step 3 in `accept`: recorded through the seam's shadow evaluation, not `attest`, and not re-routed by D4. **The shadow variant**: dispatch M with ledger purpose `shadow`, do not wait, leave the local finish byte for byte as today, and record S5. Tests: the landed tree equals the attested tree; a moved `main` and a moved container each fall back with no remote verdict consulted; a refused compare-and-swap lands nothing, including when the tip moved after step 6's read; with the main clone on another branch, step 8 checks `main` out before the swap and lands, a refused checkout lands nothing, and no tree update ever runs on another branch's working tree; with the container behind `main`, the exact-tree path lands with no `postland` run and no local run of an accepted key, while the fallback and the shadow still run the stale arm; the finish's own advisory shadows are not dispatched while M's entry is in the ledger, open or released, and a second finish of the same epic builds no candidate; with `finish-exact` in neither `shadow_at` nor `accept_at`, a resubmit's advisory shadow is dispatched as today while an older run for the bead is live; in `accept`, an evidence key's result is recorded by the shadow evaluation and is not re-routed; the shadow finish exits without waiting and opens a `shadow`, not a `gate`, entry; a `conservative`, `pr`, `loose` or shared-land hive builds no candidate; the D4 invariant holds at `finish-exact` (no local `runs/`, `verdicts/` or `carried/` record for an accepted key) |
| `bh-dc5ova` (doctor, shadow report, runbooks) | open | **Edit. The report's shadow bar:** S1-S8 with each count, its threshold and a met or not-met line, per key for S3, S4 and S6, plus the informational wall and staleness figures. The pairing of 1b.3 "In `shadow`": ingested `finish-exact` shadow records against executed local verdicts for the same (T_M, key, `cmd_hash`), carried verdicts excluded, with the count of stale finishes that yielded no executed pair shown separately. S7 reports the ingest lag beside the TTL result and does not count lag as a check failure. A finish whose shadow was suppressed or cancelled shows in S2 as "no completed run", which neither counts nor resets. Runbooks: adding `finish-exact` to `shadow_at`, moving it to `accept_at` (the per-key S4 check), and rollback. `bh doctor` notes a `finish-exact` setting that is inert in a hive (F5) |
| `bh-rvl3a7` (phase-2 workflow) | closed | **No workflow change; one follow-up test.** M is an ordinary commit by sha, and the request file names the epic as `bead`, which F1 matches, so the M run keeps the per-bead concurrency group (`bh-validate-dispatch-<bead>`, `cancel-in-progress: true`, `.github/workflows/validate-dispatch.yml:66-69`). The collision is avoided on the client (1b.3 step 3), and that rule depends on the group's exact shape. So a shape test pins the group expression and `cancel-in-progress`. If the group ever changes, for example by the stage 1 fix in "Open issues", the client rule is revisited. S8 records one run whose candidate is a merge commit |
| `bh-wdeg2j` (verifier) | in progress | None: the pins are unchanged (F3) |
| `bh-fax3mh`, `bh-nrfte2` | closed | None. The finish already passes `target_ref=base` (`work_merge.py:765-767`); the candidate argument is the executor's |

### Open issues

- **The per-bead dispatch group may also bite stage 1.** (Superseded in part by bh-gbbdbz: the
  group is now `bh-validate-dispatch-<purpose>-<backend>-<bead>`, so gate and shadow runs of one bead
  no longer cancel each other; two gate requests on one entry and purpose still do. The text
  below is the original analysis.) The phase-2 workflow's concurrency
  group is `bh-validate-dispatch-<bead>` with `cancel-in-progress: true`
  (`.github/workflows/validate-dispatch.yml:66-69`). It is meant to let a newer dispatch for
  a bead supersede an older one (`bh-dv4eo` Recommendation 2). It also cancels any two
  dispatches for one bead that should both run. The route ledger's job id,
  `<bead>-<W12>-<purpose>`, allows a gate request and a shadow request for the same bead at
  once. If the executor sends them separately, as it would at `submit` when one key is accepted
  and another is advisory only, the later dispatch cancels the earlier. A cancelled gate run is
  a post-execution `75` and runs locally (wasted, not wrong). A cancelled shadow loses its
  evidence, so stage 1's own shadow counts would accrue slowly too. This amendment's
  shadow-suppression rule (1b.3 step 3) is scoped to `finish-exact`: it applies to a bead only
  while the ledger holds a `finish-exact` entry for it and `finish-exact` is in
  `shadow_at` or `accept_at`. Applied to every bead it would cover stage 1's shadow side, but
  it would also stop a resubmit's shadow from superseding an older run, which changes stage 1,
  and it would not cover two gate requests for one bead. This collision
  probably merits its own bead against the executor (`bh-71xzhx`) and the workflow
  (`bh-rvl3a7`), for example a `lane` input in the group, checked against the request file.
  This amendment does not file it.

### Open decisions for the operator

1. **Accept stage 1b at all**, with the residual risk of 1b.7, or keep Option A. Recommended:
   accept as **Proposed → shadow only**, and decide `accept` later against the bar. A shadow
   costs a remote run per finish and changes nothing local.
2. **The column's shape.** Recommended: a seventh column `finish-exact` reached through a
   `candidate` argument to `landing_boundary` (1b.1). The alternative is a new phase string,
   which would also need its own gate profile.
3. **Where the round trip sits.** Recommended: R2, before the slot. R1 holds the slot for the
   remote wall but almost never goes stale.
4. **When `main` moved.** Recommended: fall back to today's local finish (never worse than
   today). The alternative is to exit 75 with nothing landed, and let the operator re-run.
5. **The bar's numbers**, S1-S8 as proposed, or others.
6. **Order with stage 1.** Recommended: the config refuses `finish-exact` in `accept_at` unless
   `submit` is there too, so the last gate is the last to trust.

### What this amendment does not decide

- Any other operation in `finish`: a standalone bead's merge onto `main`, a batch's
  `merge --group` onto `main`, `push-main` and `release`. A batch landing on unmoved `main`
  validates its exact tree before the land (section 2), so it could be a later candidate for
  the same mechanics.
- The shared-land path and `conservative` hives (F5).
- Stage 2 (`molecule` for nested epics), unchanged.
- A per-column `accept_keys`. One list per entry holds; a narrower list for `finish-exact` would
  need its own field.

## Amendment 2026-12-14 — the validate-ref namespace (bh-am7yv4)

**Status:** Accepted 2026-12-14 by the operator (epic `bh-6fhmnu`, bead `bh-am7yv4`).

Where this ADR names `refs/heads/validate/`, `validate/**` or `refs/heads/validate/<epic>-<short-sha>`
(the landed lane in "Context", section 8's `ref_prefix`, Amendment S1B's push of M, and its
risk table), read the effective validate-ref base: `work.validation_remote.ref_base` or a
`gh-actions` entry's `ref_base`, default `refs/heads/bh/validate/`, with the phase-1 trigger
`branches: ["bh/validate/**"]`. Nothing about trust moves with it:

- The wrapper W, the request file, `verify_wrapper` and every verdict and attestation input are
  unchanged; a verdict names C's commit and tree, never the ref.
- The push choke point still refuses any computed ref outside the effective base before git runs;
  only the root of that rule is configurable, under hard limits (a `refs/heads/` namespace with at
  least one segment, a valid ref name, never the integration branch or `refs/heads/wt/`).
- `validate-dispatch.yml` and `.github/actions/validate-setup` are not edited. The validator path
  set includes `modules/work/domain/remote_validation.py`, which this change edits (the default
  base constant), so the validator digest changes for commits that carry it: record the new
  digest per the [allow-list runbook](../runbooks/validator-digest-allow-list.md) before a
  phase-2 run of such a commit is expected to verify.
- The standing operator push grant, worded for `refs/heads/validate/*`, must be restated for the
  new base. This amendment does not restate it.

## Amendment RX (2026-12-14): the `release-exact` column

**Date:** 2026-12-14 · **Status: Accepted 2026-12-14** by the operator, steps 1 and 2 as the
target, staged (step 1 first; step 2 only against its own bar). The recorded answers are in
"Open decisions for the operator" below. · **Bead:** `bh-sb6jvj` · **Molecule:** `bh-qe5hk5` ·
**Builds on:** Amendment S1B
(its `candidate` argument to `landing_boundary`, its `shadow_at` field and its per-column
rules), which molecule `bh-df0ni0` implements. · **Would amend, if accepted:** "Terms" (one
more column and one more `landing_boundary` row), section 2 (one more column in the acceptance
table), section 6 ("Storage and reads" and "The trust seam"), section 8 (the `accept_at` and
`shadow_at` column set, and the staging list), section 11 (new edges), Amendment S1B 1b.1 (row
1b's "any other case" now also excludes the new row), and the "What this ADR does not decide"
item "Opening `finish`". Every section 1 condition, and every other rule of this ADR and of
Amendment S1B, stands as written and applies to the new column too.

This amendment is additive. It edits no text above; where it and the text above differ, the
text above governs until the operator accepts this amendment. Default off, shadow first.
Remote results are never written into the local ledger.

### Why

**Proving `main` green before `just bump` costs about an hour of local compute**, while it holds
both heavy validation slots (the operator's request of 2026-12-14, recorded on molecule
`bh-qe5hk5`). The bump refuses without that proof. `just bump` runs `bh release preflight`
through `scripts/release_transaction.py` (`_preflight`, `:266-271`, called at `:373`). The
preflight only reads; it never establishes green (`release.py:546-587`; the docstring says so
at `:554`). Its check is `_check_release` (`release.py:379-394`, called at `:565`). Under the
keys model that asks `selective_validation.attested_green(entry, cfg, rev, "release")` (`:389`).
The predicate (`selective_validation.py:224-265`) reads **only** the local validation ledger.
Every key the `release` profile requires must have a current or carried verdict from
`key_verdicts` (`validation_ledger.py:1288-1362`), and a carry needs a local qualifying source
verdict (`:1341-1350`). When the land-time runs have not already proven every release key, the
operator runs `just attest`. That is `bh release attest --if-needed` on `HEAD`
(`release.py:590-741`), which runs the missing keys locally.

**A remote verdict cannot help with that today.** `release` and `push-main` sit in the `finish`
column (Terms, `:154`). Section 2 says `finish` is never remote, and that in this fleet's
profiles `push-main` and `release` select every key (`:337-341`). Amendment S1B rejected opening
the whole column because `push-main` and `release` are "the gates before `main` leaves the
factory" (Option B, `:1005-1006`). Its 1b.4 keeps both local as the backstop (`:1265-1267`), and
its residual risk rests on that backstop (1b.7, `:1327-1328`). So a remote proof of `main` for
the bump needs its own argument, for one reader. This amendment proposes that argument.

**Two honest limits before anything else.**

- Condition 12 holds `stateful`, `root-composition` and `architecture-contracts` out of
  `accept_keys` (`:246-249`). Until molecule `bh-kc14z0` closes their runner couplings, and the
  operator accepts the condition-12 amendment that follows it, those keys need local evidence
  at the release tree whatever this amendment says.
- The recommended first step, preflight-only, **moves** the local run of the release keys from
  before the bump to after it. It does not remove it (RX.5). The saving the operator asked for
  comes only with step 2 (RX.6), which carries a larger residual risk and needs its own
  decision.

*Line numbers.* Every citation in this amendment was read on this tree. Four differ from the
bead's: the section 2 bullet "`finish` is never remote" is `:337-341`, not `:336-340`; S1B's
Option B sentence is `:1005-1006`, not `:1005-1007`; `attested_green` and its helper end at
`selective_validation.py:265` (the bead's `:270` falls inside `catalog_payload`); and the
foreground path of `attest` ends at `release.py:741` (`:742` is blank).

### Terms added

- **R**: the commit `bh release preflight` is asked about. It must be the local integration
  branch's tip. **T_R** is its tree. `just bump` commits onto R.
- **B**: the bump commit `cz bump` writes on R: the version, the changelog and `uv.lock` (the
  `attest` docstring, `release.py:611-616`), and the Cargo version files (the justfile's `bump`
  comment). **T_B** is its tree. No run has seen T_B when it is written.
- **`release-exact`**: a new column, beside S1B's `finish-exact`. In step 1 (RX.5) it holds
  exactly one reader: `bh release preflight`'s release-profile check of R. In step 2 (RX.6), if
  the operator ever accepts it, it also holds the release push's two readers of B. Every other
  operation whose target is the integration branch stays in `finish`: `push-main` and the
  pre-push hook, `bh release await`, `bh release attest`'s own local runs and its bump-parent
  check (whose step 1 relaxation, RX.5, reads config and never this column), `bh release
  preview`, and every land, exact-tree reuse and carry.
- **Release label**: the `bead` dispatch input of a `release-exact` run. It is
  `release-<the first 12 hex of the commit>`, so a run for R and a run for B never share the
  workflow's per-bead concurrency group (S1B 1b.3 step 3).

### Options

**A. Release proof stays local** (the Accepted text). Safe, and the hour stays local. *Kept as
the default and as the rollback.*

**B. Open `finish` for `release` and `push-main` wholesale.** *Rejected*, for S1B's Option B
reason: it removes the last local run before publication. `push-main` also has nothing exact to
bind: it publishes whatever has landed since the last push, not a commit a remote run was
dispatched for.

**C. Write accepted remote verdicts into the local ledger**, so that `attested_green` and every
other reader see them unchanged. *Rejected.* Section 6d keeps everything remote out of `runs/`,
`verdicts/` and `carried/`. A remote verdict in the ledger would reach every `finish` reader:
`bh release await`, the pre-push hook, the bump-parent check and exact-tree reuse at every land.
That is Option B by the back door. **Remote results are never written into the local ledger.**

**D. A column for the bump preflight only** (step 1). *Chosen, and recommended as the first
step.* The last local check before publication stays.

**E. D, then the release push's readers as well** (step 2). *A later option*, with its own
residual risk and its own acceptance (RX.6). Accepting this amendment does not accept it.

### Decision (proposed)

#### RX.1 The column and its `landing_boundary` row

The column uses S1B's keyword-only `candidate` argument (1b.1). One row is added, **before**
S1B's row 1b, and so before row 2:

| # | Input | Column |
|---|---|---|
| 1c | `candidate` is a 40 or 64 hex object id, phase is `release`, and the normalised target equals the normalised integration branch | `release-exact` |

S1B's row 1b then covers every other non-`None` candidate: another phase (`push-main`, `merge`,
`molecule` onto a container, an unknown phase), another target, or a value that is not an
object id. All of those are `finish`. Rows 1, 1a and 2-7 are unchanged. A caller that passes no
candidate gets exactly today's answer. `attest`'s existing release run already passes the
integration branch as its target with no candidate, under the comment "A release tree is on
the integration branch: the `finish` column" (`release.py:713-714`). It stays `finish`.

The function cannot see which reader is calling. That is the callers' invariant, with its own
tests: only the preflight's read passes `candidate` in step 1, and it passes R only after it has
confirmed that R is the local integration branch's tip.

The acceptance table gains a `release-exact` column. Its cells are the `finish-exact` column's,
read the same way: **attestation (opt-in)** for `gh-actions` with `dispatch: main-with-input`;
attestation for `local` and for same-host workers, as at every column; advisory for every other
row, `gitea-act` included. A `gitea-act` cell needs its own amendment, as it does for S1B.

#### RX.2 When a `release-exact` attestation counts: R1-R5

A remote verdict counts at `release-exact` only if **every condition of section 1 holds at
column `release-exact`**, unchanged, and these hold as well. They follow S1B's F1-F5 rule for
rule.

- **R1. The exact tree, and the exact commit.** The signed attestation's `candidate.commit`
  equals R and its `candidate.tree` equals T_R. Both were computed from local git when the run
  was dispatched (the run's `RunRef`), and are never read from the verdict. At read time R is
  still the local integration branch's tip, and is the commit the preflight resolves its REV to.
  `request.bead` equals R's release label: at this column it is part of the match, as at
  `finish-exact` (F1). The run's route ledger entry has boundary `release-exact`, names R, and
  has purpose `gate`. A `shadow` entry never counts, even if `release-exact` moved to
  `accept_at` while its run was in flight. An attestation of another commit never counts, even
  when its tree equals T_R.
- **R2. No reuse across columns.** An attestation recorded at `submit`, `merge` or
  `finish-exact` never counts at `release-exact`, even for an equal tree. That includes the
  `finish-exact` attestation of the M that is now `main`'s tip. A `release-exact` attestation
  never counts at any other column. In particular it never counts at `finish`, so `bh release
  await`, the pre-push hook, the bump-parent check and exact-tree reuse at every land never see
  it. Neither exact-tree reuse nor a carry moves a verdict into or out of `release-exact`, and
  that includes the bump tree (RX.7). Each proof is a run dispatched for that exact commit.
  **2026-12-29:** R2 is struck by [Amendment
  PE](#amendment-pe-accepted-2026-12-29--a-verified-result-is-proof-at-every-gate) (PE.2); in step 1
  only a sharing `submit` or `merge` read crosses it.
- **R3. The same entry, the same pins, the same allow-lists.** No new trust material is
  introduced. The entry is the one stage 1 and stage 1b use. Its pins (section 5) are
  unchanged. The validator digest must be in the same `validator_digests` allow-list, with its
  commit reachable from the local integration branch (section 4). `fence_mechanisms`,
  `fence_exempt_keys` and `accept_keys` are the same lists. A release-only pin set, identity or
  key list is refused.
- **R4. Every release key is covered.** Every key that `required_keys(entry, cfg, "release")`
  selects for T_R (in this fleet, every catalog key) is either accepted at `release-exact` for
  T_R under R1-R3 and section 1, or has local evidence at T_R exactly as today: a current
  qualifying green, or a valid carry whose source is a local verdict. A local current red
  outvotes any remote green; current always wins (`key_verdict`, `validation_ledger.py:1288-1351`).
  No key is skipped because a run was dispatched, or is still in flight. The predicate's other
  checks stay local and unchanged: the disabled-key refusal, the catalog drift check and the
  always-run checks (`selective_validation.py:251-252`, `:265`).
- **R5. The local land path, under `relaxed`.** The hive lands locally (`work.landing:
  local`), it is not a shared-integration hive (the mode `_release-origin` checks, `bh-ox5obz`),
  and its effective `work.validation` is `relaxed`. Condition 13 already covers `pr` and
  `loose`. A `conservative` hive has chosen a local run at every boundary, and `release-exact`
  would cut against that choice at the one boundary that publishes, so nothing counts there. A
  shared-integration hive releases over pushes from other frames, and binding R to a branch that
  others write needs a compare-and-swap on the shared remote, which this amendment does not
  design. In either case the preflight passes no candidate and reads the local ledger, as today.

#### RX.3 Mechanics: dispatch, ingest, read

1. **Dispatch: `bh release attest --remote [REV]`** (a new flag; bead `bh-9booql`). It resolves
   REV to a commit exactly as `attest` already does (`release.py:647-656`). It refuses unless
   that commit is the local integration branch's tip. It also refuses, and dispatches nothing,
   unless `release-exact` is in the `shadow_at` or `accept_at` of a routed `gh-actions` entry
   with `dispatch: main-with-input`. That is the default-off state. Otherwise it pushes the
   wrapper W over R to the effective validate-ref base (the validate-ref amendment above), and
   dispatches the phase-2 workflow on `main` with `sha` = R, `bead` = R's release label and
   `sign` true. The request names every key the `release` profile selects for T_R that the
   entry's `accepts.keys` admits, not only the keys in `accept_keys`, so that keys not yet
   accepted still collect evidence (as S1B 1b.3 step 3 does). The route ledger entry has
   boundary `release-exact`, names R, and has purpose `gate` (in `accept`) or `shadow`.
2. **Wait, then ingest.** By default the verb waits within the entry's `timeout`, because its
   output is the point, as with `just attest`. At return it runs `attest` with boundary
   `release-exact` and `tree` = T_R. Only an `Accepted` result is written, and only to the
   attested store (6c). Evidence keys go through S1B's shadow evaluation. A `shadow` entry
   survives the orphan pass and is ingested when terminal, as at `finish-exact`. The verb never
   writes `runs/`, `verdicts/` or `carried/` (6d), never records the legacy full-gate verdict,
   and never prints the local "attested green" line. Its own line names how many keys were
   attested remotely for R, and which keys still need local evidence.
3. **Read.** Only the preflight's call of `_check_release` (`release.py:565`) passes
   `candidate` = R and the integration branch as its target. `_check_release`'s other caller,
   `bh release preview` (`:2047`), passes neither and stays `finish`. The per-key reader behind
   `attested_green` consults the attested source after local current and local carried
   (section 6, "Storage and reads"), only at `release-exact`, and only for keys in
   `accept_keys`. Every accepted attestation is re-verified at use (section 5): the bundle
   re-verified offline, pins and allow-lists re-read from config, the TTL re-checked, and
   `counts` re-checked at `release-exact`. The preflight still never establishes green and
   never dispatches.
4. **Say what the bump rests on.** The preflight's output names each key's source (local
   current, local carried, or a `release-exact` attestation with its run URL), so the operator
   sees which proof the bump rests on before typing anything one-way.

#### RX.4 What stays in `finish`, and why

- **`push-main` and the pre-push hook.** That covers ordinary `just push`, the hook's
  `bh hive hook push-main` check (`scripts/main-push-gate.sh`), and its opt-in per-key
  acceptance (`prepush.py:310-335`). There are three reasons:
  - It is the backstop S1B relies on (1b.4, 1b.7). If `push-main` accepted a remote verdict, a
    false green at `finish-exact` and one at `release-exact` would never meet a local run. The
    stages share one validator, so they are not independent (1b.7).
  - `push-main` publishes whatever has landed since the last push. It has no dispatched exact
    commit to bind, so R1 cannot hold for it.
  - The hook runs inside a push whose connection git has already opened (`bh-53o8f`; the
    header of `scripts/main-push-gate.sh`). A remote round trip does not belong there. The hook
    is also the belt for every route to the shared branch, from any host with the hooks
    installed.
- **`bh release await`**, and so `just release`'s `_await-bump-gate`. Its keys read
  (`release.py:881`) is B's gate in step 1. `_await-bump-gate` calls `await --if-pending`,
  which returns 0 when no background marker exists, so it is not itself a gate in the
  foreground path.
- **`bh release attest`'s own runs and its bump-parent check** (`release.py:694-702`). `attest`
  writes local verdicts only, and the parent check reads local evidence only (RX.5 says what
  happens at the bump). Under step 1 the parent check may stop refusing, but that relaxation is
  keyed on config alone: it never reads a `release-exact` attestation, and it never needs R to be
  the tip, which it is not once `cz bump` has written B.
- **`bh release preview`.** It is a report, and it passes no candidate.
- **Every land, exact-tree reuse and carry**, as section 2 and S1B already say.

So under step 1 the last local check before publication remains. When B's attest ran in the
background, `just release` awaits it (`await --if-pending`, which returns 0 when no background
marker exists). The real gates are `bh release attest`'s refusal without B's local release
profile green, and the local pre-push hook that the release push goes through.

#### RX.5 Step 1 (recommended): preflight-only

**Scope.** `release-exact` is read by the preflight only. R's preflight passes on a mix of
local evidence and accepted `release-exact` attestations (R4).

**The bump tree under step 1.** `just bump` runs the preflight on R, then `cz bump` writes B on
R, then `bh release attest --if-needed` runs on B (the `bump` recipe, `justfile:1254-1257`;
`release_transaction.py:373` and `:379`). So when the bump's attest runs, the tip is B and R is
only B's parent. That attest refuses "carry-forward" unless R has a green release profile in
the local ledger: the bump-parent check (`release.py:694-702`). After a preflight that rested on
a remote key, that refusal would always fire.

The rule: **when the config accepts `release-exact` for the hive, the bump-parent check does not
refuse.** "Accepts" means `release-exact` is in the `accept_at` of a routed `gh-actions` entry
with `dispatch: main-with-input` and `mode: accept`, and the hive meets R5. That is a config read
and nothing else. The relaxation reads no attestation, no route ledger entry and no
`release-exact` verdict, and it never asks `landing_boundary` with a candidate. It does not need
R to be the tip, and it has no R1 to satisfy. So step 1 keeps exactly one reader of
`release-exact`, the preflight (Terms), and the bump-parent check stays in `finish`, reading
local evidence only (R2, RX.4). With the config not accepting `release-exact`, the refusal
stays exactly today's.

With the check relaxed, the attest of B runs the release profile on B as it does today. Each
key the release-metadata receipt marks unaffected carries from R only if R has a local
qualifying green for it, since a carry already requires one (`validation_ledger.py:1341-1350`).
It may also carry from an older local root, when high-water carry is configured
(`selective_validation.py:1247-1257`). Every other required release key runs locally on B. The
`docs` key always runs on B (`release.py:256-258`). The attest then needs B's release profile
green in the local ledger (`release.py:717-721`). `just release` reads that same local ledger
through `bh release await` (`release.py:881`), unchanged; with no background marker,
`await --if-pending` returns 0, so the refusal in `attest` and the local pre-push hook are the
real gates.

**Why keying on config alone is safe.** The relaxation never makes B's proof weaker. It can only
replace a refusal with local runs on B, and no part of B's proof comes from anything remote.
Every key lacking a local source at R runs locally on B. If R's release profile was green
locally anyway, the relaxed check behaves exactly as today. A wrong config, or a hand-run
`bh release attest --if-needed` on some other release-shaped commit, therefore costs local
compute, never a false green. What the relaxation gives up is the refusal itself: today a bump
on an unproven parent stops before any run on B, and under step 1 it runs the gap on B. The
preflight, which runs inside the same transaction before `cz bump`, still refuses an unproven R
(R4).

**Foreground or background.** Today the bump's attest of B runs in the foreground
(`justfile:1257`). Step 1 moves it to the background (`--background`, `release.py:743-776`) so
the operator does not wait in front of `just bump`. That is **new behaviour**, not today's
background path: the background child is started as plain `bh release attest` with no
`--if-needed` (`release.py:771-772`), so today it takes the legacy full-gate branch
(`release.py:733-735`) and carries nothing, and `--if-needed` is documented as ignored under
`--background` (`release.py:600-607`). A background run that takes the keys path, with the
receipt and the relaxed check, is part of `bh-9booql`. Until it lands, the relaxed check is
still correct in the foreground; only the wait stays in front of the operator.

**What step 1 saves, plainly.** The release keys the land-time runs did not prove still run
locally once per release, on B instead of on R. Total local compute per release is roughly
unchanged. What step 1 buys:

- the bump no longer waits on a local run: the remote full fan-out is about 7-7.5 minutes warm
  (Context, `bh-dv4eo` Recommendation 9), longer cold, and phase 2 runs cold until condition
  9's seed manifest exists;
- B's local gate runs in the background while the operator prepares the release, not in an
  interactive wait in front of `just bump` (once `bh-9booql`'s carrying background run lands;
  see "Foreground or background" above);
- the column, the verb and the shadow report are built and exercised while the last local check
  before publication still stands;
- every release yields paired remote and local evidence on B (RX.7), which is exactly the
  evidence step 2's bar asks for.

The operator's stated goal, an hour of local compute saved per release, is met only by step 2.
For the heavy keys it is met only after `bh-kc14z0`.

#### RX.6 Step 2, a later option: the full release-boundary accept

Under step 1's rules, a remote proof of B would save nothing. `bh release await` and the
pre-push hook read the local ledger, and on a miss the hook runs the absent keys inline
(`scripts/main-push-gate.sh`). So the full accept is, in substance, letting the release push
itself accept. `bh release await` for B, and the pre-push hook's check when, and only when, the
push is `just release`'s atomic push of B with its tag, would ask with phase `release` and
`candidate` = B, which reaches `release-exact` (row 1c). Ordinary `just push`, and every other
push, stays `finish`.

That removes the last local check before publication for every accepted key. Its residual risk
is RX.9's step 2 list. It needs its own operator decision (open decision 1) and the step 2 bar
(RX.8); accepting this amendment does not accept it. How the hook tells the release push from
an ordinary push (the tag ref on the hook's stdin, or a release-transaction marker) is that
later decision's design, not this amendment's.

*Cross-reference (bh-er64ua, not part of the amendment).* Under step 2 a host may opt in
(`release.preflight_defers_to_push`) to let the bump preflight pass without R's proof, since the
release push proves B before anything leaves. No rule above changes. See
[RELEASE-BUMP.md](../RELEASE-BUMP.md#step-2-without-rs-proof-just-bump-then-just-release-bh-er64ua).

#### RX.7 The bump tree: a second run, not a carry

B is a new tree (`release.py:611-616`). The question is how B gets `release-exact` evidence.

- **Option 1 (recommended): a second `release-exact` run on B.** After writing B, `just bump`
  fires `bh release attest --remote B` in the background. The run has its own ledger entry,
  naming B, and its own release label, so its dispatch group cannot cancel R's run. Under step
  1 its result counts for nothing: it is shadow evidence on B, paired with B's local gate, which
  runs anyway. Under step 2 it is the proof the release push reads. The cost is one more remote
  run per release (minutes of runner time, in the background) and one more public Rekor entry,
  for a commit that is published at the release anyway.
- **Option 2: a carry from a remote parent.** The release-metadata receipt
  (`_release_metadata_receipt`, `release.py:210-276`), which today carries B's keys from R's
  local verdicts, would carry from R's `release-exact` attestation instead. Section 6 writes
  such a carry to the attested store under T_B, never to `carried/`, keeping `source.producer`.
  It saves the second run. Against it: remote evidence would reach a tree no remote run saw,
  which R1 (the exact tree) and R2 (no carry into `release-exact`) refuse; the carry's safety
  would rest on a local judgment, the receipt's version-only shape check, applied to remote
  evidence; and it yields no paired evidence on B for step 2's bar. The `docs` key is
  invalidated by the receipt anyway, because the changelog changed (`release.py:256-258`), so
  it runs on B either way.

**Recommended: option 1.** R1 and R2 then stand as written, with no exception for B.

#### RX.8 Shadow first, then a bar with numbers

`release-exact` goes into `shadow_at` first. In shadow the preflight reads the local ledger only,
`just attest` still runs locally, and the shadow report (`bh-k03g64`) pairs each remote
`release-exact` verdict with the executed local verdict for the same (tree, key, `cmd_hash`).
Shadow runs are dispatched on integration-branch tips by `bh release attest --remote`, after
finishes and not only at releases, because releases are rare.

**Step 1 bar.** `release-exact` may move from `shadow_at` to `accept_at` only when **all** of
these hold:

| # | Bar | Number |
|---|---|---|
| X1 | Stage 1 in `accept` at `submit` first | at least 14 days, with zero contradicted greens (S1B's S1) |
| X2 | Completed `release-exact` shadow runs | at least 10, on distinct integration-branch tips, each paired with an executed local release-profile run of the same tree; at least 3 of them on the R of a real bump. A run with no completed result neither counts nor resets. A contradicted green resets the count to 0 |
| X3 | Contradicted greens | **zero**, at `release-exact` and across every stage 1 and stage 1b record for the keys to be accepted, defined as in S1B's S3. Each one needs a root-cause bead closed before counting restarts |
| X4 | Agreeing executed pairs per key to be listed in `accept_keys` | at least 100 across every stage, of which at least 10 at `release-exact`. Carried local verdicts do not count |
| X5 | False reds (remote red, local green) per key | at most 1 in 10 at `release-exact`, and at most 5% overall. A key above that stays out of `accept_keys` |
| X6 | Verification health | at most 10% of completed `release-exact` runs advisory for a check failure (signature, pin, fence, TTL, identity), and no identity refusal left unexplained |
| X7 | Rehearsal on a scratch hive | at least 3 end-to-end runs: a preflight passing on an accepted attestation, followed by a bump whose B gate runs locally in the background and is awaited by the release path; a preflight refused after `main` moved past the attested commit; and a preflight refused when one accepted key fails re-verification at use, or when a key outside `accept_keys` has no local evidence. Each outcome is recorded on the implementation bead |

**Step 2 bar**, in addition, before the release push may accept (open decision 1):

| # | Bar | Number |
|---|---|---|
| X8 | Step 1 in `accept` | at least 5 real releases, and at least 30 days |
| X9 | Bump-tree pairs | in every release counted by X8, B's second `release-exact` run (RX.7) and B's local gate both completed and agreed, key by key; zero contradicted greens on any B |
| X10 | Every key to be accepted at the release push already meets S1B's per-key bars | S1B's S3 and S4 (zero contradicted greens; at least 100 agreeing pairs, 20 of them at `finish-exact`), so that no key is first trusted remotely at the boundary that publishes |

**What the numbers buy.** Zero failures in 10 trials bounds the failure rate only at about 30%
(95% upper bound, the rule of three). So X2 is a smoke bar for the mechanics, and X4's 100
pairs per key, about 3% at 95%, is the agreement bar. Neither proves the absence of a validator
flaw common to every stage, which is why the residual risk (RX.9) stays when the bar is met.

**Informational, not a bar.** The report also shows the remote dispatch-to-verdict wall (p50,
p90), and the share of preflights where `main` moved after the dispatch.

#### RX.9 Residual risk, stated plainly

**Step 1.**

- **A remote false green at R lets the bump happen.** A bump is local and reversible until its
  tag leaves the machine (`bh-67utw`; `bh release recover`). Before `just release` pushes,
  every release key has run locally on R (when it carries to B from a local verdict at R), on an
  older local root (a high-water carry), or on B (RX.5). So a false green costs a wasted bump
  and a recover, and reaches nothing published.
- **Unpushed `main` history leaves the factory early.** Pushing W over R publishes `main`'s
  unpushed ancestry under the validate-ref base, and signing records R's ids in Rekor. That is
  the same as every stage 1 candidate and S1B's M. Stated, not mitigated.
- **The validator that judges is the published one.** Phase 2 dispatches on GitHub's `main`, and
  its tooling is checked out at `github.workflow_sha` (section 4). While local `main` is held
  unpushed between releases, that validator lags the tree being released. In step 1 the local
  gate on B bounds this.

**Step 2, if ever accepted.**

- **No local run of an accepted key before publication.** For every key the entry accepts, no
  local process runs that key on R, on B, or anywhere else before `main` and the tag leave the
  factory. CI then publishes from the tag (`.github/workflows/release.yml`; the justfile's
  `release` recipe). A published version cannot be re-uploaded. Recovery is a yank and a patch
  release.
- **No independent run remains.** Stage 1, stage 1b and `release-exact` run the same validator,
  with the same digest, on the same runner type. A systematic flaw passes all of them. With
  `finish-exact` and `release-exact` both accepted for a key, no independent run of that key
  remains anywhere between submit and publication. S1B's narrower argument ("A local gate still
  precedes publication", 1b.7) stops holding for that key.
- **A validator change is first judged by its predecessor.** A release that changes the
  validator path set is judged by the published, previous validator. The new validator judges
  nothing until it has been published.

The operator accepts step 1's residual by accepting this amendment, and then again, key by key,
by listing each key in `accept_keys` once its X4 count is met. Step 2's residual is accepted
only by step 2's own decision.

#### RX.10 Rollback

Remove `release-exact` from `accept_at` (or from `shadow_at`). The preflight then passes no
candidate, its column is `finish`, and it reads the local ledger exactly as today, byte for
byte. The bump-tree refusal is back to today's, and `--remote` refuses. Stage 1 and stage 1b
stay as configured. Attested records at `release-exact` stay on disk, ignored, as section 8
says of every rollback. `mode: off` still rolls back everything at once.

**Order.** Roll back in the reverse of the staging order: `release-exact` first, since the gate
closest to publication is the first to stop, then `finish-exact`, then stage 1's `submit` and
`merge`. Under open decision 5 the config refuses `release-exact` in `accept_at` unless
`submit` is there too.

**Mid-release.** A preflight running when the setting is removed re-checks `counts` at use,
finds the column no longer accepted, and refuses or passes on local evidence alone. A bump
already made on a remote proof is still safe under step 1. If B's local gate has started, it
completes, and `just release` waits on it as usual. If the setting was removed before the bump's
attest of B decided, that attest refuses as today, and the operator either runs `bh release
attest` on B locally or undoes the bump with `bh release recover`. Under step 2, a rollback
returns `bh release await` and the hook to local reads, so B's keys run locally at the push
(the hook's miss path) or ahead of it (`bh release attest --background`).

### Failure modes

| Edge | Outcome |
|---|---|
| `main` moved after R's run was dispatched | R is no longer the tip: the preflight passes no candidate for it, and R's attestation is never used for any other commit (R1). Re-dispatch for the new tip, or prove it locally |
| The preflight is asked about a commit that is not the integration tip | no candidate; `finish`; the local ledger only |
| An attestation recorded at `submit`, `merge` or `finish-exact` for a tree equal to T_R | never counts at `release-exact` (R2) |
| A `release-exact` attestation reaching `bh release await`, the pre-push hook, the bump-parent check, or exact-tree reuse at a land | impossible by the column filter: all of them are `finish` (R2; RX.4) |
| A local current red at T_R for a key with a remote green | the local red wins; the preflight refuses (R4) |
| A key outside `accept_keys`, including the three held by condition 12, with no local evidence at T_R | the preflight refuses, as today; `just attest` proves it locally (R4) |
| The attestation expires, or a pin or digest leaves an allow-list, between the run and the preflight | re-verification at use fails: advisory; the key needs local evidence (RX.3) |
| A `conservative`, `pr`, `loose` or shared-integration hive | no candidate; `finish`; today's preflight (R5; condition 13) |
| `--remote` with `release-exact` in neither list | refused; nothing is dispatched |
| A second dispatch for the same commit | the same release label, so the workflow's group cancels the earlier run: wasted, not wrong |
| B's run and R's run in flight together | distinct release labels, distinct groups; neither cancels the other |
| The bump's attest of B under step 1, after a preflight that leaned on a remote key | no refusal, because the config accepts `release-exact`; keys with a local source at R carry, and every other release key runs locally on B (RX.5) |
| The bump's attest of B when the config accepts `release-exact` but R was proven locally | the parent check passes exactly as today; nothing remote is read (RX.5) |
| The bump's attest of B when the config does not accept `release-exact` | the refusal is exactly today's (RX.5) |
| `release-exact` reaching the bump-parent check through its relaxation | impossible: the relaxation reads config only, never an attestation, a route ledger entry or the column (RX.5) |
| A remote red, error or vacuous verdict | never blocks; the key needs local evidence (section 1, "Green only"). [Amendment RR](#amendment-rr-proposed-2026-12-22--the-remote-red-policy-on_remote_red) (proposed) leaves this unchanged: `release-exact` has no local rerun to replace (RR.4) |
| A remote false green at R under step 1 | caught by B's local gate before `just release` pushes; recovered with `bh release recover` (RX.9) |
| A remote false green under step 2 | published; recovered by a yank and a patch release (RX.9) |

### Dependencies

- **Molecule `bh-df0ni0` (S1B).** It supplies the machinery this column uses: the `candidate`
  argument and its rows, `shadow_at`, the target-keyed store boundary filter, the route ledger's
  boundary and commit fields, and the shadow evaluation. Molecule `bh-qe5hk5`'s design
  dispatches its code beads only after `bh-df0ni0` has landed **and** the operator has accepted
  this amendment.
- **Molecule `bh-kc14z0` (host couplings).** Until it lands and the operator accepts the
  condition-12 amendment, `stateful`, `root-composition` and `architecture-contracts` stay out of
  `accept_keys` and need local evidence at every release tree.
- **Stage 1's prerequisites**, as S1B's F6 lists them: GH1, the admission identity-lock
  follow-up, and a real fence proof.
- **The validator path set.** New logic stays outside it. A bead that must touch it follows
  `docs/runbooks/validator-digest-allow-list.md` and records the new digest.

### Implementation deltas, per `bh-qe5hk5` bead

No code is written by this amendment. If the operator accepts it, these apply:

| Bead | Delta |
|---|---|
| `bh-0bawn4` (column and trust-seam cell) | `release-exact` in `Column`, `COLUMNS`, `LANDING_COLUMNS` and `TRUST_ACCEPT_COLUMNS` (today `modules/config/contracts.py:1677-1679`; `landing_boundary.py:62-63`); row 1c, before S1B's row 1b; the router's column order tuple. `counts` gains the `release-exact` cell (gh-actions, `main-with-input`, `mode: accept`, in `accept_at` and not in `shadow_at`, the key in `accept_keys`, condition 13, R5). `attest` at `release-exact` adds R1; the read filter enforces R2; `problems()` refuses a release-only pin set (R3) and, under open decision 5, `release-exact` in `accept_at` without `submit`. Tests: every existing row unchanged with no candidate; row 1c; row 1b for `push-main`, another target and a value that is not an object id |
| `bh-9booql` (`--remote` and the read path) | RX.3: the `--remote` flag with its refusals, the release label, the ledger entry, waiting and ingest; the preflight-only candidate on `_check_release`'s preflight call, never on `preview`, `await`, the bump-parent check or `prepush`; the per-key source lines; RX.5's bump-tree rule, keyed on config alone (the relaxed bump-parent check reads no attestation, no route ledger entry and no `release-exact` verdict, and passes no candidate); the bump's attest of B in the background as a keys-path run that carries, which is **new behaviour**, since today's background child (`release.py:771-772`) starts plain `bh release attest` with no `--if-needed` and runs the legacy full gate; RX.7's background second run on B, if open decision 2 picks it. Tests: no `runs/`, `verdicts/` or `carried/` record is ever written for a remote result; with `release-exact` in neither list every release verb is byte for byte today's; with the config accepting `release-exact`, the relaxed parent check makes no remote read and every key without a local source at R runs locally on B; the preflight stays the only caller that passes a candidate |
| `bh-k03g64` (shadow report, doctor, runbook) | X1-X10 with each count, its threshold and a met or not-met line, per key for X3, X4 and X5; the informational wall and moved-`main` figures; a runbook for `shadow_at`, `accept_at` and rollback; `bh doctor` notes a `release-exact` setting that is inert in a hive (R5) |

### Open issues

- **The release label and the workflow's plan check.** Whether the phase-2 workflow accepts a
  `bead` input that names no bead is for `bh-9booql` to prove on a scratch run (part of X7). If
  it does not, the label needs another carrier that R1 can match, through a follow-up.
- **S1B's shadow-suppression rule is not extended.** It is scoped to `finish-exact` entries.
  Release labels never collide with a bead's group, so `release-exact` needs no such rule.

### Open decisions for the operator

1. **Preflight-only versus the full release accept.** Recommended: **preflight-only** (step 1,
   RX.5) now. The full release-boundary accept (step 2, RX.6) stays a later option, decided
   against its own bar (X8-X10) and with RX.9's step 2 residual. Step 1 moves the local run
   rather than removing it; that is the price of keeping the last local check before
   publication.
   **Decided 2026-12-14:** preflight-only now (step 1); step 2 staged as the target.
2. **The bump tree: a second run versus a carry.** Recommended: **a second `release-exact` run
   on B**, in the background (RX.7, option 1). The alternative is a carry from R's remote
   attestation, which needs an exception to R1 and R2.
   **Decided 2026-12-14:** a second `release-exact` run on B, in the background (option 1).
3. **Accept this amendment at all**, or keep Option A. Recommended: accept as **Proposed →
   shadow only**, and decide `accept` later against the bar. A shadow run costs runner time and
   changes nothing local.
   **Decided 2026-12-14:** accepted, steps 1 and 2 as the staged target (see Status).
4. **The bar's numbers**, X1-X10 as proposed, or others.
   **Decided 2026-12-14:** X1-X10 as proposed.
5. **Order with stage 1.** Recommended: the config refuses `release-exact` in `accept_at`
   unless `submit` is there too, as S1B's open decision 6 does for `finish-exact`. Requiring
   `finish-exact` as well is not proposed: the two columns guard different operations.
   **Decided 2026-12-14:** the config refuses `release-exact` in `accept_at` unless `submit` is
   also accepted.

### What this amendment does not decide

- Step 2 itself, and how the pre-push hook would tell the release push from an ordinary push.
- `push-main`, which stays `finish` and local under both steps.
- A `gitea-act` cell at `release-exact`.
- A per-column `accept_keys`, as in S1B.
- Reusing a `finish-exact` attestation of `main`'s tip at `release-exact`. R2 refuses it; a
  later amendment could argue for it.
- The condition-12 amendment that `bh-kc14z0` precedes.

## Amendment C12 (accepted 2026-12-15) — condition 12's hold-out list after `bh-q442v` rows 6-12

**Date:** 2026-12-15 · **Status: Accepted 2026-12-15 by the operator (bead `bh-3rag90.5`).**
Decisions 1, 3 and 4 are accepted. Decision 2 (`root-composition`) is accepted now, **conditional**
on `bh-l3b2y8` and `bh-3rag90.3` being on `main`, and on a GitHub run of `root-composition` inside
the hardened validator fence being green with the network closed and agreeing with a local run of
the same tree. · **Bead:** `bh-vkfjje` (epic `bh-kc14z0`, the filing
of `bh-dv4eo` Recommendation 10) · **Amends:** section 1, condition 12, its hold-out list only.

The accepted text above is not edited. Where it names `stateful`, `root-composition` and
`architecture-contracts` as host-coupled or held out, read it with this amendment once it is
accepted: the `bh-q442v` row of "Context", condition 12, section 8's stage 2 entry evidence,
the "a key outside `accept_keys`" row of section 11, "Consequences" ("Host-coupled keys gain
nothing yet"), and Amendment S1B's "An honest limit", 1b.4 and "Consequences".

### Why

Condition 12 holds the three keys off `accept_keys` "until those are fixed", on `bh-q442v` E4
(the per-key reference runs) and on E5c, E5f and E5g, which are rows 6-12 of that spike's
host-coupling table. Those couplings are now closed in the tree (below). Until `stateful` and
`root-composition` can be listed, stage 1b saves nothing (Amendment S1B, "An honest
limit"), so the hold-out list is the next thing in the way.

### Evidence

**The rows.** Each fix landed after the spike was recorded (2026-12-12 21:16Z). The spike's table
now carries a dated note per row (`docs/spikes/bh-q442v-gh-runner-capability.md`).

| Row | Key | Fixed by | Verified in |
|---|---|---|---|
| 6, live config and hive registry (E5c) | `architecture-contracts` | already fixed by `bh-dyl0ba` (`26a49ca94`) and `bh-phbv8n` (`41a7c4ff7`, `fada74567`): the check reads the committed snapshot `docs/design/attest-catalog-snapshot-v1.json` | `bh-whwszb` (`872258967`): `just attest-architecture-contracts` gives the same result with an empty `BH_HOME` and with the factory's real config, and planted violations still fail. Its reviewer also ran a full runner simulation, with the same result as on the factory |
| 7, at least 12-16 CPUs (E5g) | `root-composition` | `bh-8sohkz` (`4305a611a`, landed `890cb48d7`): `cpu_count` passes through `select_engine`, `local_engine` and `describe_broker` | `bh-8sohkz`: the tests simulate a 4-CPU host and inject the count explicitly, and a guard test pins the injection. Before this, `ddd1c7801` only masked the row in the tests |
| 8, jq not in `/usr/bin` (E5f) | `stateful` | already fixed by `ddd1c7801` (`bh-zrvral`) | `bh-x37bgk` |
| 9, OpenSSH without DSA (E5f) | `stateful` | already fixed by `7a98360c2` (`bh-sesnwe`); signer policy unchanged | `bh-x37bgk` |
| 10, every always-required dep installed (E5f) | `stateful` | already fixed by `ddd1c7801` (`bh-zrvral`) | `bh-x37bgk` |
| 11, `herdr` on `PATH` (E5f) | `stateful` | already fixed by `bd4f69e74` (`bh-rbvkgv`) | `bh-x37bgk`: the files for rows 8-11 (568 tests) pass with no jq in `/usr/bin`, no `git-workspace` and no `herdr` |
| 12, host uptime over ~985 s (E5f) | `stateful` | already fixed by `bd4f69e74` (`bh-rbvkgv`) | `bh-5claop`: the `HqDeadline` test passes with a frozen monotonic clock of 1000.0, 0.5 and 1000000.0 |

**GitHub Actions, on the container's tree.** Run
[49425373032](https://github.com/beadhive/beadhive/actions/runs/49425373032) (2026-12-15
00:03Z) tested `9c284db2b`, the merge of container tip `4a2c6d978` with `main` at `1d0fda527`.
Its tree, `0463cb176`, is the container tip's own tree. Every job was green. Each job log prints
`FENCE_STATE=fenced`.

| Job | Id | Result |
|---|---|---|
| `architecture-contracts-1-of-1` | 152136336796 | green; `native-impact-map: OK (5028 tracked paths)` |
| `root-composition-1-of-1` | 152136336842 | green; 2627 passed, 9 skipped |
| `stateful-1-of-4` | 152136336805 | green; 5634 passed, 30 skipped |
| `stateful-2-of-4` | 152136336937 | green; 5631 passed, 33 skipped |
| `stateful-3-of-4` | 152136336855 | green; 5626 passed, 34 skipped |
| `stateful-4-of-4` | 152136336875 | green; 5630 passed, 37 skipped |
| `collect stateful-of-4` | 152140914583 | green |

This was a phase-1 lane run (a push to the validate ref), so it is never an attestation
(section 4). It is evidence of agreement only, which is what condition 12 asks for.

**Local executed verdicts on the factory**, all rc 0:

- `stateful`, `root-composition` and `architecture-contracts` on `main` at `2e87aad35` (tree
  `abd16f273`), 2026-12-14. `main` at `1d0fda527` (tree `0ca865a35`, the `main` side of the
  probe merge) passed `just check-all-native`.
- The same three keys on `main` at `88c5b1ed4` / `9f02de4d1` (tree `250c8a6ef`), 2026-12-15.
- `architecture-contracts` on `bh-whwszb`'s tree `c6b027f2c` (`872258967`).

No local executed verdict exists yet for the exact tree `0463cb176`. The first exact-tree pairs
come from stage 1 shadows, which bars S3, S4 and S6 count in any case (below).

### Caveat: `root-composition` and the validator's closed fence

After run 49425373032, `main` gained `bh-rlgnua` (`9f02de4d1`), whose hardened validator fence
(Amendment F1) closes the network. `root-composition`'s release smoke resolves packages from the
index (section 7, "Keys that need the network in an unfenced line"), so inside the fence that
step fails while every one of its tests passes. Run
[49423792509](https://github.com/beadhive/beadhive/actions/runs/49423792509) shows this. It
tested `bh-rlgnua`'s container `88c5b1ed4` merged with `1d0fda527`, under the hardened fence.
There, job 152130882712 passed 2626 tests and skipped 9, then failed in
`uv run --isolated --no-project --with dist/release-smoke/*.whl`, which reported
`Failed to fetch: https://pypi.org/simple/httpx/ ... dns error`. All four `stateful` shards of
that run were green. The remaining condition is `bh-l3b2y8` (molecule `bh-3rag90`), which makes
the smoke run offline inside the fence. That is not a host coupling of `bh-q442v`'s table, but
it is a remote red that a local run does not show, so it holds the key out all the same.

### Decision (proposed)

1. **`stateful` and `architecture-contracts` leave condition 12's hold-out list.** Their
   `bh-q442v` couplings are fixed. Both keys were green on GitHub on the container's tree, and
   green locally on the nearest trees (above).
2. **`root-composition` leaves it only when `bh-l3b2y8` has landed on `main`.** It is merged
   only into its molecule container `bh-3rag90` (`316cf0b32`), not yet `main`. That also needs a
   GitHub run of the key inside the hardened validator fence that is green with the network
   closed and agrees with a local run of the same tree. Until then, condition 12 reads: "today
   `root-composition` (`bh-l3b2y8`)". When the operator accepts this amendment, the accepting
   line can take that half now, or wait for the run.
3. **Off the hold-out list is not on `accept_keys`.** This amendment changes no configuration.
   `accept_keys` stays operator fleet config and stays empty by default. Condition 12 still
   reads it from local config, never from the verdict. A key is listed only after the shadow
   evidence its stage asks for: for stage 1b, bars S3 (zero contradicted greens), S4 (at least
   100 agreeing executed pairs) and S6 (false reds).
4. **`architecture-contracts` also needs `fence_exempt_keys`.** It has no fenced leg, so its
   remote verdicts are `not-applicable` (section 7). A `not-applicable` verdict counts only if
   the operator lists the key in `fence_exempt_keys`, which defaults to empty. Leaving the
   hold-out list does not change that.

### What this amendment does not decide

- Any value of `accept_keys`, `fence_exempt_keys` or `mode`.
- Stage 2, and the evidence of section 8 that it asks for. Rows 6-12 being fixed is one part of
  that evidence. Shadow agreement is still to come.
- Rows 1-5 of `bh-q442v`'s table. The runner works around them, and they never held a key out.

## Amendment LC (accepted 2026-12-20) — the seeded leg cache

**Date:** 2026-12-20 · **Status: LC.1-LC.5 accepted 2026-12-20 by the operator** (GO on
decision `bh-gdm9u6`, option (c): "GO on bh-gdm9u6 with option (c)"). **LC.6 is proposed, not
accepted:** it belongs to the spike's option (b), which is NO-GO for now. · **Spike:**
`bh-64mw8a` (spike molecule `bh-en19rc`; `docs/spikes/bh-64mw8a-shared-sccache.md`, section
"Proposed trust-ADR text", which lands with `bh-en19rc`) · **Applied by:** bead `bh-3wuq9z` ·
**Implementation molecule:** `bh-00n4zk` · **Amends:** section 1 condition 9 (adds the seeding
procedure it presupposes), section 6 (the `cache` field), section 8 (`seed_identity`).

It narrows nothing above it and adds no new trust root. No rule above is changed: condition 9,
the `cache` rows of section 6 a and b, and section 8's `seed_identity` pin and its refusal only
gained a cross-reference pointing here (condition 9's as a dated note). Until `bh-00n4zk`
lands and a seed is built and shown, condition 9's "*Design, not tested*" still holds: only
cache `none` qualifies and phase 2 runs cold.

**Why.** The spike measured four ways to share a Rust compile cache between validation runs.
A live shared cache (sccache's GitHub Actions backend, or any store a candidate job can write)
cannot count, because nothing verifies an entry's content. Turning `BH_VALIDATE_LEG_CACHE` on
as it is today makes every remote rust verdict advisory. The shape that counts is the one
condition 9 already describes: a seeding run of `main`'s own tree, a signed manifest of the
content's digest, and a verified exact-key restore. Its content is the `target/` snapshot the
leg cache already saves, the fastest mechanism measured (about 110 s off the rust test leg's
compile). The cache's transport does not matter once the content is verified, so the GitHub
Actions cache is a fine carrier.

**LC.1 What may be seeded.** Only a run of the seed workflow, dispatched on `refs/heads/main`
with no candidate input, building the tree it checked out, may produce a seed. Its build job
holds no `id-token`; a separate signing job that checks out and runs nothing signs a manifest
`{cache_key, content_digest, tree, toolchain_digest, lock_digest}` under `seed_identity` and the
seed predicate type. `seed_identity` equal to `identity` stays refused. The seed workflow is
the only workflow that declares `cache-mode: write`.

**LC.2 What a candidate leg may do.** Restore by exact key only; verify the manifest's
signature and identity, and recompute the restored content's digest, from the tooling checkout
before any candidate code runs; on success record `restore-verified` with `manifest_sha256`; on
any failure delete the restored content and run cold with `none`. A candidate run never saves a
cache, in any mode, and this is enforced by the token: every job that runs candidate code runs
under `cache-mode: read` (or `none`). A live shared compile cache (sccache on GHA, S3, or any
store a candidate job can write) is never `restore-verified`, whatever its client
configuration.

**LC.3 What counts.** The verifier counts `none` and `restore-verified` only. `save` and
`restore-unverified` stay advisory. This holds under `authority: signed` and under Amendment
BT.5's `authority: trusted`: the cache condition protects one candidate's verdict from another
candidate's code, which is a correctness check, not an authenticity check, so BT.5 does not
waive it. An operator who wants unverified caches to count must say so in a separate, global,
default-off `accept_unverified_cache` setting that warns like BT.5 does.

> Amendment BT (the validation broker as the trust boundary, with BT.5's insecure, opt-in
> `authority: trusted`) is proposed by spike `bh-c996y0` (molecule `bh-0wkdo2`) and is not yet
> appended to this ADR. LC.3 binds either way: under today's signed-only rules, and under BT.5
> if and when it is accepted. Nothing in this amendment adds `accept_unverified_cache`; it only
> names the one form such a setting could take.

**LC.4 Residual risk, stated plainly.** A restored seed carries cargo's incremental state from
`main`'s build; a compiler or cargo incremental bug could make a warm build differ from a cold
one. The seed is trusted code, so this is an accuracy risk, not a poisoning path; a cold run
of the same tree (`none`) remains the tie-breaker.

**LC.5 Rollback.** Stop dispatching the seed workflow, or remove `seed_identity`: every leg
runs cold and records `none`, and every host of LC.6 drops its pulled layer, as before this
amendment. (While LC.6 is not accepted there are no such hosts, and the first half is the whole
rollback.)

**LC.6 Hosts outside GitHub (proposed, not accepted).** *Recorded for a later decision; it is
not part of the 2026-12-20 acceptance and nothing may rely on it.* The factory or a frame may read
a seed only as a read-only lower tier of its own compile cache, pulled over its own outbound
connection, and only after verifying the seed's attestation under `seed_identity` (signer
workflow = the seed workflow, source ref `refs/heads/main`, GitHub-hosted runner). It never
reads the output of a `validate-dispatch` run, a candidate run or another host, and never
writes back. A local verdict produced with an unverified layer is advisory. No host outside
GitHub ever produces a seed for the runners.

> LC.6 is the spike's option (b) (Recommendation 7): feasible, but NO-GO for now, because the
> factory's own sccache pin bump gains more for less. Revisit it only for a host that is cold
> and downstream of the runners (a new frame or orb), after the seed of LC.1 exists. Accepting
> it takes its own operator decision.

### What this amendment does not decide

- Any value of `seed_identity`, `accept_keys` or `mode`. `seed_identity` is fleet-owned
  `work.validation_trust.<name>` config, and stays empty (only cache `none`) until the operator
  publishes it.
- The seed workflow's name, its cadence beyond "a run of `main`", or the content digest's exact
  algorithm; those are `bh-00n4zk`'s implementation beads.
- `accept_unverified_cache`, LC.6, and Amendment BT.

## Amendment GP (proposed 2026-12-21) — the validator's git, built on `main` and restored read-only

**Date:** 2026-12-21 · **Status: Proposed** (the operator accepts it with the validator digest
it changes, below). · **Bead:** `bh-atzrge` (epic `bh-uqw6rh`, from spike `bh-64mw8a` E2 and its
Recommendation 8) · **Amends:** section 4 (adds one file to the validator path set) and reads
section 1, condition 9 (states why the restored git is not a cache in its sense). Nothing above
is edited, and no condition is narrowed or waived.

### Why

`validate-setup` built git 2.55.0, the oracle corpus's exact version (`scripts/toolchain.toml`
`[tools.git]`), from source on every job of every run: about 56 s of a 96-134 s setup
(`bh-64mw8a` E2). Every key of every run paid it. It is the largest setup cost a validate job has.

### What changes

- **One producer, on `main` only.** `.github/workflows/validate-git.yml` runs on a push to
  `main` that touches the git recipe, weekly, or on a manual dispatch. Its one job has
  `if: github.ref == 'refs/heads/main'` and a `contents: read` token. It checks out `main`'s own
  commit, takes no input, runs no candidate code, builds git with the same installer from the
  same pinned source tarball into the same root (`/opt/bh-validate/git`), and uploads that root
  as an artifact named by its exact key.
- **The key is exact.** `bh-git-<version>-<ImageOS>-<arch>-<recipe>`, where `<recipe>` is a
  digest of the whole `[tools.git]` entry (version, source url and sha256, make flags, apt build
  deps), the install root, the installer (`scripts/install_toolchain.py`) and the producer file.
  There is no prefix fallback. A change to any of them is a new key, so a validate job restores
  only a build made by exactly the recipe and producer its own tooling checkout pins.
- **Validate jobs restore read-only and verify before any candidate code runs.** In
  `validate-setup` (from the tooling checkout), `git_prebuilt.py restore` takes the newest
  successful run of the producer file on `main`, from a push, schedule or dispatch, in this
  repository (never a fork), and that run's own artifact under the key. It checks the zip
  against GitHub's recorded artifact digest, checks the pack's manifest (key, version and the
  tarball's sha256), unpacks under the `data` extraction filter into an empty root, and requires
  `git --version` to be exactly the pinned version with every shared library resolved. Any miss
  or failure removes the root and builds from source, exactly as before; it is never red. Either
  way, `git_prebuilt.py check` asserts the exact version before the job goes on. The jobs that run
  the setup's full profile (`shard`, `shard-unfenced`, `leg`) get `actions: read` so they can
  read the producer's artifact. That grants no write: no cache save, no artifact delete, no
  dispatch.

### How it fits condition 9

Condition 9 is about **a cache that candidate code could have written**: the GitHub cache scope
of `main` is shared, every phase-2 job runs on `main`, and candidate code holds the job's
runtime token, so it can save an entry another candidate later restores. None of that holds for
the restored git:

1. **No candidate job can write it.** An artifact belongs to the run that uploaded it, and a
   job's runtime token uploads only into its own run. A validate job's token cannot dispatch the
   producer (that needs `actions: write`) or push `main` (`contents: write`). The restore accepts
   only the producer's runs on `main` from trusted events, so an artifact uploaded by a validate
   job, under the same name, is never selected: it belongs to a `validate-dispatch` run.
2. **Its writer runs only `main`'s tree.** The producer checks out `main`'s own commit and nothing
   else. Its inputs are the validator's own files, so the restored git is validator tooling, of
   the same class as the pinned tool downloads, not candidate output.
3. **It is checked before candidate code runs, and a failed check runs cold.** This is the same
   order condition 9 asks of `restore-verified`.
4. **It is pinned by the validator digest.** The producer file joins section 4's path set
   (`validator_digest.VALIDATOR_TOOLING_PATHS`), and the key binds the producer, the installer
   and the recipe. So the validator that accepted an artifact is exactly the one the operator
   allow-listed.

So a shard's `cache` stays `none`, and the leg cache (`LEG_CACHE`) is unchanged. The difference
from a pinned tool download is stated plainly: the git bytes are not pinned by a digest in the
tree, because a from-source build is not byte-reproducible across runner images. Their trust root
is GitHub's binding of an artifact to its run, plus branch protection on `main`. The tooling
checkout of `github.workflow_sha` already relies on both, so this adds no new trust root.

### Residuals, stated

- **An older build of the same recipe.** The artifact can come from a producer run at an earlier
  `main` commit than `workflow_sha`, but only with the same key: the same recipe, installer and
  producer file.
- **Runner image drift.** The key names the image (`ImageOS`, for example `ubuntu24`), not its
  weekly `ImageVersion`. Both are logged. A library the build needs that is missing or changed
  shows as an unresolved library or a version mismatch, and the job builds from source.
- **The API budget.** A restore makes three REST calls with the job token (about 1,000 calls an
  hour per repository). An exhausted budget means a 403, so the job builds from source.
- **`validate.yml` (phase 1) is unchanged.** Its jobs stay `contents: read` only. The lookup
  fails there, and git builds from source. That lane is advisory in any case (section 4).

### The validator digest changes

Adding the producer file to the path set and changing `.github/actions/validate-setup/`,
`scripts/install_toolchain.py` and `scripts/toolchain.toml` changes the validator digest.
Accept mode refuses the new digest until the operator adds it to `validator_digests`. The
operator computes it at the **release tag** that carries this change, after the push, never from
an unpushed tree, and adds it to the allow-list (additive; the old digest can stay while older
runs are verified).

### Rollback

Disable the producer workflow and let its artifacts expire (35 days): every job builds git from
source again. Do not delete the file on its own: it is in the validator path set, and a path-set
entry that matches no file fails the digest closed. Reverting the bead restores the old setup
and the old validator digest.

## Amendment VP (proposed 2026-12-22) — verify the validator over the run's attested path set

**Date:** 2026-12-22 · **Status: Proposed** (acceptance is the operator's). · **Bead:**
`bh-x66bre` (epic `bh-7sfaiq`) · **Amends:** section 4, the verifier's recomputation of the
validator digest. The allow-list, the reachability check and every refusal of section 4 stand.
No allow-list entry and no trust config changes.

### Why

v0.54.3 added `.github/workflows/validate-git.yml` to the path set (Amendment GP). Its
release-exact run was green, but every remote key was refused with `validator-digest-mismatch`:
the validator path(s) were absent at the commit. A run's validator is `github.workflow_sha`, the
pushed `main` (v0.54.2), and that commit's own path set has no such file. The verifier
recomputed the digest at `workflow_sha` with the **candidate's** path-set constant, so it named a
file that does not exist there. Every release that changes the path set would repeat this.

### Decision (proposed)

The verifier recomputes the digest at `workflow_sha` over the path set the run attested
(`validator.paths` of the key attestation, which the writer records with the digest from its own
constant at `workflow_sha`). It requires, in order:

1. the attested set names the pinned verdict workflow, and covers every blob at `workflow_sha`
   under each directory entry of the candidate's path set (`.github/actions/validate-setup/`).
   A candidate directory wholly absent at `workflow_sha` is a new entry and has nothing to cover;
2. every attested path is a regular-file blob at `workflow_sha`. A path absent there still
   refuses (`validator-digest-mismatch`), so nothing that names a missing file is accepted;
3. the digest recomputed over that set, and the sorted set itself, equal the signed ones
   (`validator-digest-mismatch`);
4. the digest is in `validator_digests` (`validator-digest-unknown`).

The schema requires `validator.paths`, so an attestation without a path set is refused by the
schema (`attestation-schema`) before this check, as before.

### Why a run cannot shrink its path set

The digest is the sha256 of the sorted `<path> <blob id>` lines, so it covers the paths as well
as their blobs. Each allow-listed digest was taken over a full path set by the operator, after
the push. A run that drops a file from its attested set produces the digest of a different set
of lines. That digest is not on the allow-list, so step 4 refuses it. A run cannot find a
shrunk set that hashes to an allow-listed digest without a sha256 collision. Step 3 stops a run
from attesting an allow-listed digest over blobs that `workflow_sha` does not hold.

The path-set constant is itself in the digest. It lives in
`modules/work/domain/validator_digest.py`, which is in the set. So an allow-listed digest pins the
constant that defines the set, and a commit whose constant differs has a different digest.

One gap remains that the allow-list alone does not close. A directory entry covers every blob
under it, and a file added under a validator directory after the operator took a digest would
sit outside a set that lists only the earlier files. Step 1 closes it, using the candidate's
directory entries. This is the same coverage the candidate's own rule required. The directory
entries are the candidate's, not the run's; that is safe because an allow-listed digest pins the
identical blobs, so a candidate whose directory entries differ cannot widen what is accepted.

### What this accepts that section 4 did not

Only a run whose attested set differs from the candidate's expansion at `workflow_sha`, and whose
digest over that set is allow-listed. That set is the path set of a validator the operator
already allow-listed: its exact paths and blobs, at a commit reachable from the integration
branch. In practice this is the release that changes the path set (v0.54.3, and `bh-00n4zk`
next), verified against the previous validator it actually ran. Every input section 4 accepted
is still accepted: an attested set equal to the candidate's expansion passes steps 1 to 3 with
the same digest.

### What this amendment does not decide

- Which digests are on `validator_digests`. That remains the operator's step at each release
  tag.
- The writer. It already records `validator: {digest, paths}`, and it is unchanged, so the
  validator digest does not change with this amendment.

## Amendment RR (proposed 2026-12-22) — the remote-red policy, `on_remote_red`

**Date:** 2026-12-22 · **Status: Proposed.** Acceptance is the operator's. Nothing here is
accepted, and until it is, section 1's "Green only" stands exactly as written. · **Bead:**
`bh-s0nx4u` (epic `bh-cn0m6d`, seed `bh-hjx8bo`) · **Amends:** section 1, "Green only", at gate
placements only; section 8 (two new fields on a trust entry); and the "A remote red" rows of
section 11 and of Amendment S1B's failure modes; and the shadow report's definition of a red
report (`read_remote_reds`, which S1B's S6 and RX's X5 count through; implementation delta 3).
Above this amendment, each of the first four places gains only a pointer here, and so does
Amendment RX's "A remote red" row, which this amendment leaves unchanged. No condition of section 1
is narrowed or waived. Under the default `local`, no gate result changes, byte for byte. The shadow
report does change under every policy: delta 3 matches a red report by run, so some reports
classed red today are classed `unverified` (RR.5, open decision 6), and its new `refused under
fail` column is new output, empty unless a key is under `fail`.

### Why

Section 1 says a remote red never blocks: the boundary treats the key as having no remote verdict
and runs it locally, so that a host-coupled failure on the runner (`bh-q442v` E5) cannot refuse a
tree that is green on the factory. In code, `RoutedGate.finish`
(`modules/work/application/validation_router.py:837-880`) re-routes every key that does not end
green and accepted to a local entry and runs the **whole** key there. A remote red takes that
branch at `:996-1004`, before any signed material is read and before `attest_checked` (`:1022`),
so it writes no trust report.

That protects against false reds. It also charges a full local run of the key for every **true**
red. On 2026-12-21/22 every genuine remote red did that, and epic `bh-cn0m6d` records that
dispatchers killed those local runs by hand:

| Molecule | The remote red | What the local rerun cost | The fix |
|---|---|---|---|
| `bh-ecvn5w` | Run 50960055011, the `finish-exact` candidate `19cc9f87fa34`, shard `stateful-4-of-6`: one teardown error from the data-read guard. `tests/test_release_lane.py::test_recover_apply_ends_the_lane` read `src/beadhive/release.py` with no `reads_repo` marker. 4065 tests passed (`bh-ecvn5w.5`) | The whole `stateful` key. After about 6 minutes it was 2% done, and memory was at 26 of 47 GB on a host with no swap. That host OOM-killed a session the same day. The dispatcher killed the rerun by pid (`bh-hjx8bo`) | `55763b83c`: one marker line |
| `bh-qxzifj` | Run 50979697487, shard `stateful-4-of-6`: `tests/test_fleet_reader_guard.py::test_every_widened_value_and_new_key_has_a_floor` found no reader floor for `work.gate.stateful_probe` (`bh-qxzifj.4`) | The whole `stateful` key, killed by hand (`bh-cn0m6d`) | `c2b22958a`: one `KEY_MIN_READER` entry in `src/beadhive/fleet_reader_guard.py`, a source change, plus one line in the probe's test list |
| `bh-0c2k1i` | A red of `stateful` (`bh-cn0m6d`). Its run id and failing tests are not recorded there | The whole `stateful` key, killed by hand (`bh-cn0m6d`) | `3664237d9`: two marker changes. The two tests were named by the molecule's **local** validation in `bh work finish`: `stateful` red with 24984 passed and two teardown errors from the data-read guard, in `tests/test_attest_rust_key.py` and `tests/test_rust_check_subset.py` (`bh-0c2k1i.5`) |

The seed `bh-hjx8bo` records two such reds on 2026-12-21: `bh-ecvn5w`'s and one in the probe of
`bh-00n4zk`, of which it records nothing more. Across these reds, epic `bh-cn0m6d` records a full
local rerun of 8-16 minutes and up to 26 GB.

Every one of them was a true red. Each whose failing tests are recorded named one or two. Each
was fixed by a change of a few lines: a test marker for `bh-ecvn5w` and `bh-0c2k1i`, and for
`bh-qxzifj` a reader-floor entry in source code. A local run of only the failing test file
reproduced the `bh-0c2k1i` failures: `bh-0c2k1i.5` did so with `BH_DATA_READ_GUARD=enforce uv
run python scripts/pytest_with_report.py -n 2 <file>`. The full local rerun could only confirm the
red, and it held the validation lock and most of the host's memory while it did so.

### Terms added

- **Decided exit code.** An integer from 1 to 127, except 75, 124, 126 and 127. A decided red's
  signed `exit_code`, and the `exit_code` of each of its failing shards, must be one. Every other
  value has a cause that the verdict cannot tell apart from the host:
  - `0` is a pass. A passing shard of a decided red has exit `0` (item 5 below). No failing shard
    and no signed document of a decided red may.
  - `75` is UNKNOWN (`validation_router.py:135`). A shard whose key command exits `75` is still
    written as `outcome: fail` (`modules/work/domain/remote_validation.py:971`: any non-zero exit
    is `fail`), with an empty `problems`. `scripts/osv-license-gate.sh` exits `75` when deps.dev
    or osv.dev is unreachable, which a closed fence causes. The memory guard exits `75` when
    admission times out (`src/beadhive/validation_memory_cli.py:84`). Both are host conditions,
    not test results.
  - A negative value, or 128 and above, is a death by signal. Nothing in the verdict tells a
    signal the host sent from one the code caused. A shell reports a child killed by `SIGKILL`
    as `137`. `validate_runner` returns `Popen.wait()` for the process it starts
    (`scripts/validate_runner.py:519-534`), and that is negative when that process itself is
    killed, for example `-9`. `--exit-code` takes any integer
    (`bootstrap/remote_validation.py:417`), so `-9` reaches the verdict unchanged. A rule of "128
    or more" alone would let it through.
  - `124` is the test watchdog's timeout exit (`scripts/test-watchdog.py:60`). A slow runner
    causes it as readily as a hung test does.
  - `126` and `127` are the shell's "cannot execute" and "not found", which a tool missing from
    the runner image causes. `scripts/osv-license-gate.sh` exits `127` when its scanner is
    missing or rejects its input.

- **Decided red.** A remote red of key K at tree T and boundary B, returned to a **gate**
  placement (route ledger purpose `gate`) at `submit`, `merge` or `finish-exact` (RR.4). It is
  decided only when K is not a leg-split key (below the items) and all nine items below hold. They
  are checked in this order, and the first item that fails ends the check: the red is not decided,
  it is handled as `local` (RR.2, RR.3),
  and the gate line names that item. Every item can only send a red to `local`. None can make a
  red decided.

  1. **The run is the gate's own.** Every step that `attest_checked` takes before the seam holds
     (`modules/work/application/route_ledger.py:919-960`). The route ledger has a `gate` entry
     for the result's run. The producer cross-check finds no mismatch. The routed entry is the
     one the ledger recorded. For a signed result, the ledger's run id and attempt are the
     result's (`run_binding_problem`). At an exact column, the run was dispatched for B (S1B F2,
     RX R2), and the ledger entry's facts ride on the result, which `finish-exact`'s `candidate`
     check (F1) reads.
  2. **The trust report fails only on the outcome.** `ConfiguredTrustPolicy.evaluate` returns a
     report, so the entry's mode is not `off`. Every check in that report that
     `trust_policy.expected_checks(B)` lists holds, except `green` and `shard-verdicts`. Those
     are the return-time checks, with `finish-landing` and `candidate` only at the exact columns.
     They are not all of `trust_policy.CHECKS`, which also lists the at-use checks
     `stored-material` and `column` that are never evaluated at return time. `shard-verdicts`
     may fail only because the fetched shards aggregate to `red`, never because no shard of K
     was fetched or a shard was planned for another count (`_shard_verdicts_check`). So the
     verdict is signed and verified under the entry's pins (conditions 4, 10 and 11). Its
     validator digest is allow-listed (5). It names T and the local catalog's `cmd_hash` for K
     (6). Its signed shard lists name every shard once (7, the `shards` check). Where JUnit is
     expected, the merged report matches its signed digest and is not vacuous (7, the `junit`
     check). It is fenced or exempt (8), restored no unverified cache (9), ran on a GitHub-hosted
     runner, and is bound to the run the route ledger dispatched (3). `counts` is true for it (2,
     12 and 13), which every gate placement already requires: the router places a gate job on a
     remote entry only when `counts` holds
     (`modules/work/application/validation_routing.py:350`).
  3. **The signed document is a red with nothing missing.** It has `outcome: fail`, an empty
     `problems`, and a decided exit code as its `exit_code`. An empty `problems` means that the
     writer folded in every shard 1..N. A missing, refused, malformed or mismatched shard, or a
     lost report, each adds a problem (`bootstrap/remote_attestation_writer.py:737-772`). So
     `shards.verdict_sha256` lists N digests, in shard order. An empty `problems` does **not**
     mean every shard passed or failed. The writer adds "a shard reported error" only when no
     shard failed (the `elif` at `remote_attestation_writer.py:814-817`), so a shard with
     `outcome: error` can sit beside a failing one with `problems` still empty. Item 5 reads it.
  4. **The fetched shard set is complete, and it is the signed one.** `fetch` returned exactly
     one verdict of K for each shard 1..N, each planned for N, and none carries `problems`, so
     none was marked `unreconciled` (`modules/work/contracts/remote_backend.py:354-365`). A
     refused shard is absent from `fetch`, so completeness also rules out a refusal. For each
     shard i, the `verdict-v2-<label>.json` in the same downloaded `verdict-<label>` artifact
     hashes to the i-th digest of the signed `shards.verdict_sha256`, and its `outcome` and
     `exit_code` are those of the fetched verdict. Nothing on the client makes this comparison
     today. `trust_policy` only counts the digests (`_shards`), and `aggregate_key` returns `red`
     at the first fetched `fail`, before it checks that the set is complete
     (`modules/work/application/validation_routing.py:544-545`). Without this item, items 5-9
     would not see every shard. `fetch` leaves out a shard that has no acceptable verdict (the
     module docstring of `remote_backend_gh.py`), and the signed `exit_code` is only the
     lowest-index failed shard's (`remote_attestation_writer.py:812-813`). So a shard that
     exited `75`, or died by signal, could sit beside a genuine failure and go unread.
  5. **Every shard passed or failed, and nothing else.** Each fetched shard of K is either
     `outcome: pass` with `exit_code` `0`, or `outcome: fail` with a decided exit code. At least
     one shard is `fail`. Passing shards beside the failing ones are expected: a red of one shard
     in six leaves five green. A shard with any other outcome makes the red not decided. That
     includes `error`, with a null `exit_code`, which the shard job writes when the key could not
     run (`--error`, `bootstrap/remote_validation.py:269`, `:418`) or its checkout does not name
     the candidate (`modules/work/domain/remote_validation.py:959-971`). Item 3 shows that such a
     shard can leave the signed `problems` empty. Item 4 does not always see it either: for a key
     in `NON_PYTEST_KEYS`, a shard with no counts adds no reconciliation problem
     (`modules/work/contracts/remote_backend.py:338-343`), and a key of one shard is not
     reconciled at all. A `pass` with a non-zero exit, or a `fail` with exit `0`, null or outside
     the decided range, also makes the red not decided. Item 3 already holds the signed
     `exit_code` to the range. It is the lowest-index failing shard's, so once item 4 holds, the
     two agree.
  6. **A key without JUnit is a declared non-pytest key.** Where the signed `junit.expected` is
     false, K is in the client's `NON_PYTEST_KEYS`
     (`modules/work/domain/advisory_verdict.py:42`). Otherwise the red is not decided. A pytest
     key whose verdicts say `junit_expected: false` would otherwise be decided on its exit codes
     alone. `counts_problem` is what refuses a pytest key with no counts
     (`advisory_verdict.py:182-197`). For a red, `aggregate_key` never calls it: it returns
     `red` at `validation_routing.py:545`, before the call at `:556`, and the `shard-verdicts`
     check is the one item 2 lets fail. `fetch` calls it only inside `reconcile_shards`, which
     skips a key of one shard (`remote_backend_gh.py:523`). And `_junit` passes when no JUnit
     report is expected (`modules/work/application/trust_policy.py:1126-1129`). So for a pytest
     key of one shard, nothing else would stop it.
  7. **Each shard's reports are its signed ones.** Where the signed `junit.expected` is true, the
     reports read for shard i are exactly the files that its `verdict-v2` names in `junit`, and
     each hashes to its `junit_sha256` entry. The writer checks the same thing
     (`_shard_reports`, `remote_attestation_writer.py:636-650`). A named report that is missing
     or does not match its digest makes the red not decided. `fetch`'s `junit_paths` are not
     those files as they stand. They are every `pytest-*.xml` found in the shard's
     `junit-<label>` artifact (`remote_backend_gh.py:514-520`), and `cross_check_junit` compares
     only their names and counts with the verdict's, not their digests
     (`advisory_verdict.py:200-221`).
  8. **For a key that expects JUnit, every failing shard names a failing test case.** The signed
     merged report has `junit.failed + junit.errors >= 1`. Each shard with `outcome: fail` has at
     least one failed or errored test case in its own reports (item 7). A passing shard needs
     none. A failing exit with no failing test case is a failure outside the tests (a plugin, a
     session hook, a crash before a report was written), and nothing ties it to the tree. The
     item is per failing shard so that every failing exit is explained by a failing test case of
     its own shard, not by a count that another shard's reports make up.
  9. **No failing test case is a crashed worker.** No failure or error in the reports of item 7
     carries pytest-xdist's crash text, `worker '<id>' crashed while running '<node id>'`
     (`xdist/dsession.py`, `handle_crashitem`). xdist reports a worker process that died as a
     failing case of the test it was running, and pytest then exits `1`. Two host conditions end
     a worker that way: the runner's out-of-memory killer, and pytest-timeout, whose `thread`
     method ends the process when one test runs past 600 seconds (`pyproject.toml`,
     `timeout = 600`). The text is written by candidate code, so this item, like every other,
     can only turn a red into `local`.

  Items 7-9 apply only where JUnit is expected. Where it is not, item 6 has required K to be in
  `NON_PYTEST_KEYS`, and the red is decided on its exit codes alone. RR.5 states what that
  leaves.

  **A leg-split key is never decided.** Today that is `rust`, the one key in the workflow's
  `LEG_KEYS` (`rust:5`, `.github/workflows/validate-dispatch.yml:202`). Its one verdict is folded
  from its legs by `legs-combine`, and `legs_report` (`scripts/validate_runner.py:987-993`) takes
  the first failed leg's `rc` and drops the leg-level problems whenever any leg failed: a missing,
  malformed or foreign leg, or another leg's `75`, `124`, `137` or negative exit. The signed
  document then shows one clean failing shard with an empty `problems`, so items 3-5 pass on a
  result the gate has not seen whole. The client holds the leg-split keys in one list beside
  `NON_PYTEST_KEYS`, pinned by a test to the workflow's `LEG_KEYS`. A red of a key in it is
  handled as `local` before item 1 is checked, and the gate line names it as a leg-split key. This
  holds until a leg condition is built: `legs.json` names every leg 1..N, has no problems, and each
  leg's `rc` is `0` or a decided exit code. `fetch` would then have to download `legs.json` too,
  which today it does not (`remote_backend_gh.py:514`). That condition is outside this amendment.

- **Remote-red policy.** What a gate does with a decided red: `local`, `fail` or `reproduce`.

**The worked case, `bh-ecvn5w`.** Run 50960055011 ran `stateful` in six shards for the
`finish-exact` candidate `19cc9f87fa34`. Shard `stateful-4-of-6` failed, with one teardown error
from the data-read guard in `test_recover_apply_ends_the_lane`. The other five passed. Had the
entry accepted `stateful` at `finish-exact`, the nine items read as follows:

| Item | What the record shows | Holds? |
|---|---|---|
| 1 | The run was dispatched for `finish-exact` by the gate | yes, if its ledger entry and binding check out, as for any gate run |
| 2 | The record says nothing that fails any check but `green` and `shard-verdicts`, and the shards aggregate to `red` | yes, if the bundle verifies |
| 3 | All six shards' verdicts were written, so `problems` is empty, and the signed `exit_code` is shard 4's `1` | yes |
| 4 | Six verdicts, one per shard, each planned for six, with counts that sum to the collect document's | yes, if the `verdict-v2` digests match |
| 5 | Shards 1-3, 5 and 6: `pass`, exit `0`. Shard 4: `fail`, exit `1`, a decided exit code | yes |
| 6 | `stateful` runs pytest, and its verdicts expect JUnit | yes (trivially) |
| 7 | Shard 4's `pytest-*.xml` reports are the ones its `verdict-v2` names | yes, if they hash to their digests |
| 8 | The merged report has one error. Shard 4's own report has the errored case | yes |
| 9 | The error is the data-read guard's, not xdist's crash text | yes |

So that red is decided. Under `fail`, the gate would have stopped at once with exit `1`, naming
run 50960055011, shard `stateful-4-of-6` and the test, and no local `stateful` run would have
followed. This is why item 5 allows exit `0` on a passing shard. A rule that held every shard's
exit code to the decided range would have made this red, with its five green shards, not decided.

Item 3 matters. The writer reports `fail` when any shard genuinely failed, even when another shard
is missing or a report was lost (`remote_attestation_writer.py`, the outcome rule; `bh-n9iils`).
Such a red is not decided. It behaves as `local`.

Items 4 and 5, and the decided exit code, matter as much. Without them, a `75` would be decided,
and under `fail` the gate would get `75` as K's result. The local gate reads `75` as unknown
(`selective_validation.py:121-123`, `:2452-2456`): a required key blocks, and an optional key
passes silently with "not required (optional unknown)". Neither is today's behaviour, which
reruns the key locally. A signal death, a missing tool, or a shard that never reached a result
would be refused as a red of the tree. Every item is conservative. A genuine red that exits
outside the range, that has an `error` shard beside it, that fails outside any test case, or
whose shard set the gate cannot see whole, runs locally as today. That costs time and refuses
nothing.

### Decision (proposed)

#### RR.1 The setting

Two new fields on a `work.validation_trust.<entry-name>` entry, the model
`ValidationTrustConfig` (`src/beadhive/modules/config/contracts.py:2473`):

```yaml
work:
  validation_trust:                # global layer only, as every trust field (section 8)
    gh-actions:                    # the routing entry's name
      # ...the fields of section 8, unchanged...
      on_remote_red: local         # local | fail; reproduce is reserved (RR.6)
      on_remote_red_keys: {}       # per-key override, key name -> local | fail
```

- **The per-key override wins** over the entry's value, for that key only. A key that is not
  listed takes the entry's value. An entry with neither field takes `local`.
- **It is per entry and per key, not per column.** A key's policy applies at every column where
  the entry accepts that key (RR.4 names the columns where it can take effect).
- **Keys are attest-key names**, under the same name rule as `accept_keys` (`_check_names`). A
  value outside the enum is refused by the schema.
- **`reproduce` is refused by the schema until its implementation lands** (RR.6). No config may
  name a policy that the reader cannot carry out. When it lands, the release that allows it
  widens a value and records a `VALUE_MIN_READER` floor (RR.7).
- **A policy only takes effect where a gate placement exists.** `on_remote_red: fail` on an
  entry whose `mode` is not `accept`, or whose `accept_at` names none of `submit`, `merge` and
  `finish-exact`, or an override for a key that is not in `accept_keys`, is **inert**. So is
  `fail` for a leg-split key (`rust`), which is inert because its red is never decided ("Terms
  added"). An inert policy is never refused, and `bh doctor` notes it. It is not refused because
  the rollbacks of section 8 (`mode: off`, `accept_keys: []`) must stay valid config whatever
  these fields say.
- **There is no per-hive or per-host value**, as for every trust field: `trust_layer_problems`
  refuses a `work.validation_trust` set in a per-hive layer, and the host partition has no trust
  key (`modules/config/application/partition.py:157`). A hive that wants `local` for a remote
  entry's keys can only leave that entry out of its routing `backends`.

#### RR.2 What each policy does with a decided red

| Policy | Outcome |
|---|---|
| `local` (the default) | Today's behaviour, byte for byte: the key is re-routed with every remote excluded, and its local run is its result (section 1, "Green only") |
| `fail` | The gate fails at once for K, as a red of K fails it today. K's result is the signed `exit_code`, which a decided red guarantees is in the decided range (1-127, not 75, 124, 126 or 127), so it always reads as a red and never as unknown. That includes the gate's fail-fast, where it is set, and it takes effect at once, inside the wait (implementation delta 2). No local run of K follows. The gate's line names the remote run (URL, run id), the failing shards and, where the merged JUnit report has them, the failing test names, and says that the policy was `fail`. Test names are written by candidate code, so the line strips control characters and ANSI escape sequences from each name, cuts each to 200 characters, and prints at most 10, with a count of the rest |
| `reproduce` (RR.6, outlined, not built) | Only the failing tests are rerun locally, under the key's own command and environment. Reproduced: the gate fails at once, naming the remote run and the local reproduction. Not reproduced: the key runs locally in full, as under `local`. No test names available: as `local` |

Under `fail`, nothing is written to the local `runs/`, `verdicts/` or `carried/` records for K, as
for an accepted green (the D4 invariant of the routing ADR). A remote red is never a verdict that
exact-tree reuse can read. The decided red's trust report **is** recorded, together with its
shard verdicts in the advisory store, so that the shadow report can count it once K runs locally
on T (RR.5, implementation delta 3). Today a gate red records neither. The policy that was
applied is one additive field of the trust report's record, written beside the fields it has today
(`modules/work/application/attested_store.py:154-172`), as `ledger` and `shadow` already are, each
only when it applies. It is written only on the report of a decided red under `fail`, which is the
only report this amendment adds. It is never written under `local`, which records no gate red, and
never on a green's report. The record's `schema` stays 1, and the shadow report's reader checks
only the fields it names (`shadow_report.py`, `_report_ok`), so an older reader ignores the
field.

A red that `fail` evaluates and finds **not** decided (RR.3) is handled as `local` in full: it is
re-routed and run locally, and neither its trust report nor its shard verdicts are recorded.
Only its gate line differs, naming the first item of a decided red that failed ("Terms added").
It is not recorded because `fail` would never have refused it, so it says nothing about `fail`'s
false-red rate, and recording it would give `local` a record it does not have today (open
decision 5).

#### RR.3 What always behaves as `local`

Whatever the setting, any remote result that is not a decided red takes today's path:

| The result | Why it is not decided |
|---|---|
| `error` (a shard missing, unreconciled or foreign; an upload that failed; a timeout, cancel or lost run, which is the post-execution `75`) | infrastructure, not a test result (section 9; routing ADR D7) |
| `vacuous` (JUnit expected, but no test ran or every test skipped) | condition 7 |
| `fail` of a leg-split key (`rust`) | not decided before item 1: its legs are folded into one verdict that drops the other legs' problems and exits, so the gate cannot see them |
| `fail` that does not come from the gate's own run: no `gate` ledger entry, a producer mismatch, another routed entry, another run or attempt, or a run dispatched for another column | item 1: the run is not the one the gate dispatched |
| `fail` with non-empty `problems` | item 3: a shard's evidence is missing |
| `fail` where a shard of K was not fetched, was fetched twice or for another count, carries `problems`, or has a `verdict-v2` that does not hash to its signed digest or does not match the fetched verdict | item 4: the gate cannot see the signed shard set whole, and an unseen shard can hide a `75` or a signal death |
| `fail` beside a shard with outcome `error` (null exit), `vacuous` or any outcome but `pass` and `fail`, or beside a `pass` with a non-zero exit, even with the signed `problems` empty | item 5: that shard is neither a pass nor a decided failure, and the writer adds no problem for an `error` shard once another shard failed |
| `fail` where the signed exit code, or a failing shard's, is `75` | items 3 and 5, the decided exit code: UNKNOWN, not a red. A network dependency the fence closed, or the memory guard's admission timeout |
| `fail` where the signed exit code, or a failing shard's, is negative or `128` or more | items 3 and 5, the decided exit code: a death by signal, which the host can cause as easily as the code |
| `fail` where the signed exit code, or a failing shard's, is `124`, `126` or `127` | items 3 and 5, the decided exit code: the watchdog's timeout, or a tool the runner cannot execute or find |
| `fail` whose signed `junit.expected` is false, of a key that is not in `NON_PYTEST_KEYS` | item 6: a pytest key that claims no JUnit would be decided on exit codes alone |
| `fail` of a JUnit key where a report that a shard's `verdict-v2` names is missing, or does not hash to its `junit_sha256` entry | item 7: the gate would read reports that no signature covers |
| `fail` of a JUnit key where the merged report, or any failing shard, has no failed or errored test case | item 8: a failure outside the tests, which nothing ties to the tree |
| `fail` where any failing test case is xdist's crashed-worker report | item 9: a worker death, which the host's memory or speed can cause |
| Unfenced, `mixed`, an unknown fence mechanism, or a v1 verdict | section 7: advisory, always |
| Unsigned (no attestation or bundle), or bytes that do not reproduce | condition 4 |
| Not verified: signature, pins, trusted root, TTL, identity, run or request binding, a validator digest that is not allow-listed, an unverified cache, a runner that is not GitHub-hosted | conditions 3-6 and 9-11 |
| Any red from a shadow or advisory run | it never gates (section 8) |

The rule is the same as for a green: a red counts for anything only if it passed every check a
green would need. It never counts on less. A leg-split key's red never counts, because no check
yet reads its legs whole.

#### RR.4 Where it applies

- **At gate placements, in the router's wait.** These are `submit`, `merge` and `finish-exact`,
  where `RoutedGate.finish` today re-routes a red to a local entry. A `finish-exact` that `fail`
  stops lands nothing: M is not landed, as when a local finish run is red.
- **Not at `release-exact`.** `bh release attest --remote` ingests and never reruns a red
  locally (RX.3), and the preflight already refuses a key with no local evidence (R4). The
  setting changes nothing there. That dispatch drives the same `RoutedGate.finish`, with a
  `run_local` that runs nothing and reports that the key needs local evidence
  (`selective_validation.py:1816-1854`), so the implementation leaves that path as it is.
- **Local evidence is read first.** At an ordinary gate, a qualifying local green or a carried
  verdict for (T, K, `cmd_hash`) is reused before anything is routed (`reuse_exact_tree`,
  `selective_validation.py:2155-2169`), so K is never dispatched and no remote red can arise to
  override it.

#### RR.5 The trade for `fail`, and the rates on record

**What `fail` gives up.** Under `local`, a host-coupled false red costs a local run. Under
`fail`, it **refuses a tree that is green on the factory**. That is the exact case "Green only"
was written to prevent (`bh-q442v` E5). At `submit` it bounces a bead. At `finish-exact` it stops
a molecule from landing. Recovery is a fleet config change: set the key's override back to
`local` and run the gate again. Publishing fleet config is the operator's, so an unattended run
that hits a false red stalls until the operator acts. A runner image update can bring in a new
host coupling with no change in the tree, so a key that was clean yesterday can produce one.

**What the measurement sees today.** The shadow report counts a false red only as a pair: a
trust report whose remote result is red, and an executed local run of the same (T, `cmd_hash`)
that is green (status `disagree`, `modules/work/application/shadow_report.py`). It calls a report
red only when a shard record of the same tree, key and entry in the advisory store has outcome
`fail` (`read_remote_reds`, `shadow_report.py:270-287`). That match is not by run. Once any
`fail` record exists for (T, K, entry), every report for T that is not clean is classed red
as well, even one that failed on its signature and came from another run. Delta 3 keys the match
by run, under every policy, `local` included: that is a change to the shadow report's definition of
a red report, not to any gate (open decision 6). Keying by run has its own limit. The advisory store
keeps one record per (T, K, shard), and a re-ingest of the same shard replaces it
(`ingest_advisory`,
`src/beadhive/validation_records.py:938-967`). So a later run whose shard records are stored for
the same tree and key overwrites an earlier run's `fail` records, and the earlier run's report is
then classed `unverified`, not red. The loss errs toward `unverified`: a red, true or false, can go
uncounted, and no red is ever invented. Trust reports are written in three places only:

- by `attest` (`trust_policy.py:651-668`), which the router calls for an aggregate `pass` only
  (`validation_router.py:1022`);
- by the shadow evaluation of the evidence keys that ride a gate request (Amendment S1B step 3;
  `validation_router.py:1051-1116`);
- by the reclaim pass's ingest of a `shadow` request, which also stores its shard records. The
  records are stored at `bootstrap/validation_routing.py:221-228`, and the report is written by
  `store.write_report` at `:287`.

A gate red returns at `validation_router.py:996-1004`, before `attest_checked`. When the run
completes, its ledger entry is closed (`route_ledger.py`, `close`), so reclaim never ingests its
shard verdicts either. So once a key is accepted at a column, its false reds there are **not
counted today, under `local`**. The local rerun runs, but nothing pairs with it. Moving a key to
`fail` takes no measurement away from those columns, because there is none.

**So the bar is read from shadow-era pairs.** These are the pairs of `shadow` requests, from the
time the entry ran the key in `shadow` mode at that column. An evidence key's report is written,
but its shard records ride the same closed gate entry, so the report of an evidence red shows
`unverified`, not red. Shadow-era pairs age. A runner image update
can bring in a host coupling after the last shadow pair, and nothing at the gate would show it
under either policy.

**`fail` records what `local` does not.** Under `fail` (RR.2, delta 3), a decided red writes its
trust report, naming the policy, and stores its shard records, so the shadow report sees a red.
In `bh doctor`'s shadow section, that report has no local verdict on T yet. Delta 3 counts it
in its own column of the key's `entry/key` row, `refused under fail`, not as `pending`, because
for a true red no local run on T ever follows: the fix makes a new tree. If K later runs
locally on T, for example after the operator's recovery below, the report pairs as usual:
`agree` if that run is red, and `disagree`, a false red, if it is green. That pair is counted
against S6 at `finish-exact`, as any other. X5 is not affected: `release-exact` never reruns a
red locally in any case (RR.4).

**What a decided red still lets through.** The nine items of a decided red exclude the host
conditions that leave a mark the gate can read: an exit code, a missing shard, a failure outside
any test case, a crashed xdist worker. They cannot exclude a host condition that makes a test
fail in the ordinary way. Two such cases are named here:

- **A host kill that is not a worker's death.** The out-of-memory killer can end a process that a
  test started rather than an xdist worker. The test then fails, or errors in teardown, as any
  failing test does, pytest exits `1`, and every item holds. The same holds for a test that
  needs the network and fails on an assertion under the closed fence. Item 9, the crashed-worker
  item, catches only a death that the verdict shows, by an exit code or by xdist's crash text.
  Where a key runs under the memory guard, a limit kill keeps the child's own positive exit
  (`src/beadhive/validation_memory_cli.py:103-106`, `return rc if rc > 0 else 137`), so a guard
  kill can surface as exit `1`, a decided exit code.
- **A key that runs no pytest.** Its verdict has `junit.expected` false (the runner sets it
  from the key's pytest lines, `scripts/validate_runner.py:584`), so it has exit codes only.
  Only the keys in `NON_PYTEST_KEYS` can be decided that way
  (`modules/work/domain/advisory_verdict.py:42`; item 6): `docs`, `demos`, `unit` and
  `architecture-contracts`. `rust` is in the list too, but it
  is a leg-split key and never decided. Any other key whose verdict claims no JUnit is `local`. A
  tool in one of those keys that fails on a host condition with an ordinary exit code, rather than
  `75`, is decided. Concretely, `unit`, `docs` and `architecture-contracts` run unfenced
  (`FENCE_NOT_APPLICABLE_KEYS`, `validate-dispatch.yml:198`), and `unit` runs the license gate,
  which reaches deps.dev and osv.dev: a network failure there that ends in an ordinary exit `1`
  rather than `75` is decided. `rust` would add `cargo`'s exit `101` on a crates.io failure, but
  it is never decided.

Under `fail`, each of these refuses a tree that is green on the factory. Nothing in the verdict
separates them from a true red. The bar below is the only bound on them.

**So `fail` suits keys whose false-red rate is measured at or near 0.** S6 and X5 are bars for
accepting **greens**: at most 1 in 20 per key at `finish-exact` (1 in 10 at `release-exact`), and
at most 5% overall. Meeting them is not enough for `fail`. A key that meets S6 with false reds
on record should stay `local`. *Recommended, for the operator to decide:* list a key as `fail`
only when `bh doctor`'s shadow section shows `disagree 0` in that key's `entry/key` row, with at
least S4's 100 agreeing pairs behind it, and with shadow-era pairs at each column where the
entry accepts the key (the row sums the columns; each pair keeps its `boundary`). Even 0 in 100
bounds the rate only at about 3% (95% upper bound, the rule of three; 1b.6, "What the numbers
buy"). So one gate in about 30 refusing a green tree is not ruled out. That residual, and the
ageing of the pairs above, is the trade the operator accepts per key.

**The rates on record.** No per-key S6 or X5 count is written down in this ADR, in the runbooks
(`docs/runbooks/finish-exact.md`, `docs/runbooks/release-exact.md`) or in `bh-q442v`. The counts
are live, in `bh doctor`'s shadow section, and the operator reads them when choosing. What *is*
on record:

- `bh-q442v` E4, run 7 (before the fixes): `stateful` was red on GitHub with 8 host-coupled
  tests and `root-composition` with 2. That was a false red on every run of those keys at the
  time. Amendment C12 records the fixes (rows 6-12) and a green `stateful` on run 49425373032
  (4 of 4 shards) that agrees with the local runs on the nearest trees. The `stateful` red
  failed 8 test cases (`docs/spikes/bh-q442v-gh-runner-capability.md`, E4 and E5f). A red of
  that shape, signed and verified under today's pipeline, passes every item of a decided red,
  so under `fail` it would refuse the tree. It is the first case of "What a decided red still
  lets through".
- C12, "Caveat": `root-composition` went red under the closed fence on run 49423792509 (its
  release smoke needs the network) while every one of its tests passed. That is a false red. It
  holds the key out until `bh-l3b2y8`, and it is the reason `root-composition` must not be listed
  `fail` before then. That red would not have been decided: `root-composition` runs pytest, so its
  verdict expects JUnit (the runner sets `junit_expected` from the key's pytest lines,
  `scripts/validate_runner.py:584`), and a report with no failing test case fails item 8.
  Had its verdict claimed no JUnit, item 6 would have made it `local`, because the key is not in
  `NON_PYTEST_KEYS`. A false red of the same key that fails a test would be decided, so the hold stands.
- The reds of 2026-12-21/22 ("Why") were all true reds of `stateful`. This is anecdote, not a
  rate. Reds that someone noticed by hand are a biased sample, and the absence of a recorded
  false red for `stateful` since rows 8-12 were fixed is not a measured zero.

#### RR.6 `reproduce`: outlined only, not in scope

The epic `bh-cn0m6d` builds `local` and `fail` only. `reproduce` is outlined here so that its
inputs are known, and it is refused by the schema until it is built and accepted.

- **The failing test names already travel. Nothing new needs uploading for pytest keys.** Each
  shard job of `validate-dispatch` uploads a `junit-<label>` artifact holding its
  `reports/pytest-*.xml`, `run/junit-keys.txt.gz` (the `classname::name` of every test it ran)
  and `run/key.log`. The shard job stages those files at
  `.github/workflows/validate-dispatch.yml:430-440` and uploads them, with up to three attempts,
  at `:502-545`. The client already
  downloads it for every shard verdict that names JUnit reports (`remote_backend_gh.py`,
  `fetch`). The attest job's merged report is retained beside the bundle as `junit-<key>.xml`,
  and its digest is signed (`junit.sha256`, condition 7). A failing test is a `<testcase>` with a
  `<failure>` or `<error>` child. Teardown errors such as the data-read guard's, which were the
  `bh-ecvn5w` and `bh-0c2k1i` reds, are `<error>`.
- **No test names means `local`.** That covers keys that run no pytest (`junit.expected` false),
  a failure with no test case (a collection error at module level, a crash before any report was
  written), and a name that maps to no locally collected test or to more than one. JUnit names a
  test by `classname` and `name`, not by pytest node id, so the reproducer maps each name to a
  node id against the key's own local collection.
- **The names are hints, never evidence.** The report is signed, but candidate code wrote its
  contents inside the fence. So the names only choose what runs first locally. A reproduced
  failure is a local red, and it stands on its own. A name that does not reproduce falls back to
  the full local key. A lying report can therefore only cost time. It can neither refuse a green
  tree nor pass a red one.
- **It runs under the key's own command and environment**, selecting only those tests: the
  isolation wrapper, the key's pytest plugins and its guard settings (`stateful` runs
  `BH_DATA_READ_GUARD=enforce`). A guard-only failure therefore reproduces. A bare `pytest <id>`
  would miss both of the teardown reds above.
- **Not reproduced** (a flake, or a host-coupled false red): the full key runs locally, which is
  today's cost. Today's pairing would **not** count it: a gate red writes no trust report (RR.5).
  `reproduce` has to evaluate the red before it reruns anything (delta 2), so it can record the
  red's report and shard records as `fail` does (delta 3). The full local run on T then pairs
  with that report, and a green run counts as a false red (`disagree`; S6 at `finish-exact`).
  The record also says "not reproduced", so the report can show the two kinds apart.
- **Open for its own amendment:** a cap on the number of named tests above which it behaves as
  `local`; whether the local subset run is recorded as an executed run (it is never a verdict
  of K, because a subset is not the key); and the slot the subset run takes under the
  validation lock.
- **Deferred acceptance rows.** Three rows of `bh-hjx8bo`'s acceptance table are `reproduce`
  rows, and neither this amendment nor `bh-u5qrn2` meets them: "`reproduce`, remote red naming
  N tests that also fail locally" (the gate fails in about the time of those N tests),
  "`reproduce`, the named tests pass locally (false red)" (the full key runs locally, and the
  false red is recorded for the S6/X5 budget), and "`reproduce` with no test ids, or an
  error/vacuous verdict" (behaves as `local`). They are deferred to `reproduce`'s own amendment
  and its implementation bead. The other rows of that table fall to this amendment and to
  `bh-u5qrn2`.

#### RR.7 Config placement and the reader floor

- **Where the keys live.** `work.validation_trust.<entry-name>.on_remote_red` and
  `work.validation_trust.<entry-name>.on_remote_red_keys` go in the fleet config document's
  top-level `work:` mapping, which is the global layer (`global_trust`,
  `modules/config/application/validation_routing.py:97`). They are never under
  `hives.<id>.work`, which is refused, and never in a host's file, which has no trust key.
  `<entry-name>` is the routing entry's name, as for every trust field. In section 8's example it
  is `gh-actions`.
- **The floor.** Every config section forbids unknown keys, so a reader older than the release
  that adds these fields rejects the whole fleet document that carries them. `KEY_MIN_READER`
  (`src/beadhive/fleet_reader_guard.py`) gets the release that ships the implementation
  (`bh-u5qrn2`): **0.54.6** if it lands before that release is cut, otherwise **0.54.7**.
  (`pyproject.toml` is at 0.54.5 today, and `work.gate.check_subset` already holds a 0.54.6
  floor.)
- **The guard cannot see this key as it stands.** `minimum_for` matches **literal** dotted
  prefixes, and a trust field's dotted path carries the entry's name. For
  `work.validation_trust.gh-actions.on_remote_red`, the longest match is `work.validation_trust`,
  whose floor is **0.49.0** (checked on this tree, 2026-12-22). A plain entry
  `work.validation_trust.on_remote_red` would never match. So a reader on 0.49.0-0.54.5 would
  pass the guard and then reject the document. The implementation must make the entry name
  generic before the lookup (for example, `_schema_key` maps `work.validation_trust.<name>.` to a
  fixed placeholder such as `work.validation_trust.*.`), record both fields under that form, and
  test that a reader below the floor is refused. The schema-diff test
  `test_every_widened_value_and_new_key_has_a_floor` does not walk `additionalProperties`, so it
  will not catch a missing floor here. The later `reproduce` value needs the same form in
  `VALUE_MIN_READER`.
- **The same gap already exists.** `shadow_at` (first in v0.49.4) and `release_push` (v0.50.0)
  also resolve to the 0.49.0 floor. Fixing them is outside this amendment. The normalisation
  above would let a follow-up record their real floors.

#### RR.8 Rollback

Remove both fields, or set `on_remote_red: local` with no overrides. That is today's gate
result, byte for byte. The shadow report keeps delta 3's by-run match, which does not depend on
the policy (open decision 6). Existing trust reports stay on disk. Section 8's rollbacks (`mode: off`,
`accept_at: []`, `accept_keys: []`) also make every policy inert, because no gate placement is
then remote.

### Failure modes

| Edge | Outcome |
|---|---|
| A decided red, policy `local` | today's path: the key runs locally (section 1). No trust report is written, so a false red here is not counted, as today (RR.5) |
| A decided red, policy `fail` | the gate fails for K at once, with an exit code in the decided range (never `75`, never a signal), and names the remote run; fail-fast stops the keys still waiting; no local run; no local `runs/`, `verdicts/` or `carried/` record. Its trust report and shard records are written, and `bh doctor` counts it as `refused under fail` in the key's shadow row (RR.5) |
| A false red under `fail` | the green tree is refused. Recovery is the operator's: override the key to `local` and run the gate again. If K then runs locally on T, the report recorded under `fail` pairs with that run as `disagree`, and the shadow report counts it (RR.5). The new red under `local` records nothing |
| A red that is not decided (RR.3), including any exit code outside the decided range, an `error` shard beside a failing one, a pytest key that claims no JUnit, any shard the gate did not fetch whole, and any red of a leg-split key (`rust`) | `local`, whatever the setting. Under `fail` it is evaluated, and then handled exactly as `local`: no trust report or shard record is written, and only its gate line names the first item that failed (RR.2) |
| One failing shard beside passing ones, every item holding (the `bh-ecvn5w` shape) | decided: under `fail` the gate fails at once with the failing shard's exit code; under `local` the key runs locally, as today |
| A false red that a decided red's items cannot see: a host kill of a test's own process, a network-dependent assertion, a host failure in a key that runs no pytest | refused under `fail` as a true red would be. The bar of RR.5 is the only bound |
| A red from a shadow or advisory run | never gates |
| A red at `release-exact` | unchanged: the key needs local evidence (RR.4; RX R4). The policy is never consulted there, so no signed material is read for it and no report is written (delta 2) |
| A qualifying local green or a carried verdict exists for (T, K, `cmd_hash`) at an ordinary gate | it is reused first and K is never routed, so no remote red arises (RR.4) |
| A candidate poisons `main`'s cache scope so that a later candidate goes red | that red restored an unverified cache, so it is not decided: `local` (condition 9) |
| A failing test name carries terminal escapes or is very long | the gate line strips control characters and ANSI escapes, cuts each name to 200 characters and prints at most 10 (RR.2) |
| A third party tries to block a tree with a forged red | a decided red needs the pinned signer identity and the route ledger's run binding (conditions 3 and 4); a candidate can only make its own tree red, which is a true red |
| `reproduce` in config before it is built | refused by the schema |
| `fail` on an entry not in `mode: accept`, or an override for a key outside `accept_keys` | inert; `bh doctor` notes it; never refused (RR.1) |
| Either field in a per-hive or host layer | refused, as every trust field (section 8) |
| A fleet reader older than the floor | refused by the reader guard at publish time, once RR.7's normalisation lands. Without it, the guard passes the publish and that reader rejects the document |

### Implementation deltas, for `bh-u5qrn2`

1. **Config.** The two fields on `ValidationTrustConfig`, with `reproduce` refused. Regenerate the
   schema. Add the client's list of leg-split keys beside `NON_PYTEST_KEYS`, with a test that pins
   it to the workflow's `LEG_KEYS`. Add the `bh doctor` inert notes of RR.1, and the reader floor
   with its normalisation and test (RR.7).
2. **Router.** In `RoutedGate`'s per-key decision (`validation_router.py:996-1004`), a red under a
   policy other than `local`, **at a column other than `release-exact`**, first reads the signed
   material and checks the nine items of a decided red in order ("Terms added"), stopping at the
   first that fails. A red of a leg-split key is handled as `local` before any of them.
   - **Item 1 is every step that `attest_checked` takes before the seam**
     (`route_ledger.py:919-960`): finding the `gate` ledger entry for the result's run, the
     producer cross-check, the routed-entry match, the run binding, the S1B F2 / RX R2 column
     refusal, and, at an exact column, replacing the result's `ledger` with the ledger entry's
     facts, which the `candidate` check (F1) needs. The implementation factors those steps out of
     `attest_checked` into one function that both paths call, so that the red path cannot drift
     from the green one. On the red path it is stricter: item 1 requires a `gate` entry for the
     run, which `attest_checked` does not require for an unsigned result. That is harmless, since
     item 2 refuses an unsigned result in any case. Leaving out the facts would fail `candidate` at
     `finish-exact` for every red, which item 2 would then read as not decided.
   - **Item 2 is the seam's report of every check**, which the decision needs (an `Advisory` alone
     does not say which checks failed). It uses the evaluation that records nothing
     (`ConfiguredTrustPolicy.evaluate`, not `attest`), so that a red found not decided leaves no
     record (RR.2).
   - **Items 3-9 are read from material the report does not carry.** They need three things that
     `fetch` does not hand over today: each shard's `verdict-v2-<label>.json` bytes from the
     downloaded `verdict-<label>` artifact, to compare with the signed `shards.verdict_sha256`
     (item 4); each shard's outcome and exit code, already on the fetched verdicts (item 5); and
     each shard's own JUnit reports, checked against the digests its `verdict-v2` lists before any
     is read (item 7). The reports are already downloaded, as `junit_paths`, but nothing checks
     their digests. Item 6 reads the client's `NON_PYTEST_KEYS`.

   If the red is decided and the resolved policy for (entry, K) is `fail`, K's result is the
   signed exit code and K is not re-routed. Otherwise today's branch runs unchanged. Under
   `local`, nothing new is read, so the path stays byte for byte. At `release-exact` the policy
   is never consulted:
   `dispatch_release`'s `run_local` records each key that is not accepted as needing local
   evidence (`selective_validation.py:1839-1854`), and a red must still reach it there, so that
   path stays as it is (RR.4).

   **Fail-fast fires inside the wait.** The caller sets its fail-fast in two places today: in its
   loop over the local keys (`selective_validation.py:2426-2427`), before the wait begins, and in
   the `run_local` it passes to `finish` (`:2436-2437`). Inside the wait, only that `run_local` sets
   it. `finish` reads it through `stopped()` at the top of each poll round
   (`validation_router.py:849`) and before each re-routed key's local run (`:869-879`). A red that
   `finish` decides under `fail` must set it at once, through a hook the caller passes in (for
   example, a callback on each decided result), not after `finish` returns. Otherwise the keys
   already re-routed to a local entry still run in full after the gate is known to be red, which is
   the cost this amendment removes.
3. **Output and record.** The gate line of RR.2, with its test names stripped of control characters
   and ANSI escapes, each cut to 200 characters, and at most 10 shown. Under `fail`, a decided red's
   trust report is recorded with the policy applied, as one additive field of the record (RR.2), and
   its shard verdicts are stored in the advisory store (as reclaim's ingest does for a `shadow`
   request, `bootstrap/validation_routing.py:221-228`), so that the shadow report reads the report
   as red. A red that is evaluated and found not decided records neither (RR.2). Under every
   policy, `local` included, `read_remote_reds` keys its set by run as well as by tree, key and
   entry, which amends the shadow report's definition of a red report (open decision 6): a shard
   record's `run_url` names its run, and a trust report's `binding` holds its `run_id`. Then a
   report is red only when a `fail` record
   of its own run exists, not one of an earlier run of the same tree (RR.5). The store still keeps
   one record per (T, K, shard) (`validation_records.py:938-967`), so a later run's records
   replace an earlier run's, and that earlier report is then classed `unverified`. This delta
   accepts that loss, which errs toward `unverified` (RR.5). Keeping a record per run is outside
   it. The shadow report and `bh doctor`'s shadow section count a red report recorded under `fail`
   that has no local verdict on T as `refused under fail`, in its own column of the `entry/key`
   row, never as `pending`. Once a local executed run on T exists, it pairs as any other report
   (RR.5).
4. **Tests.** Use the fake backend and injected clocks, with no real GitHub run.
   - **Decided, the positive cases.** One failing shard, exit `1`, beside passing shards with exit
     `0`, every item holding, is decided. Under `fail` the gate fails at once with exit `1`, and
     under `local` the key runs locally. Use the `bh-ecvn5w` shape: six shards, shard 4 failing
     on one errored teardown. Also: a single-shard key that fails; and a key in `NON_PYTEST_KEYS`
     with `junit.expected` false that fails with exit `1`.
   - **Not decided, each read as `local` under `fail`:** every row of RR.3. That includes exit
     `75`; exits `-9`, `137`, `124`, `126` and `127`, both as a failing shard's and as the signed
     exit code; a failing shard beside a shard that was not fetched, was refused, or was marked
     `unreconciled`; a failing shard beside a shard with outcome `error` and a null exit, with the
     signed `problems` empty, for a pytest key and for a key in `NON_PYTEST_KEYS`; a `pass` shard
     with a non-zero exit; a `verdict-v2` whose digest is not the signed one; a pytest key, of one
     shard and of several, whose verdicts claim `junit_expected: false`; a shard report that does
     not hash to its `verdict-v2` digest, and one that is named but missing; a failing shard with
     no failing case of its own beside one that has one; xdist's crashed-worker report; a run
     that fails item 1, for example one dispatched for another column; and a red of `rust`, the
     leg-split key, whose signed document is one clean failing shard with an empty `problems`.
     The pin test fails when the workflow's `LEG_KEYS` names a key the client's list does not.
   - **Cover also** the `release-exact` path unchanged under `fail`; a fail-fast that stops a
     re-routed key before its local run; the policy field on a decided red's record under `fail`,
     its absence under `local`, and an older reader reading it; a red found not decided leaving no
     record; a later unclean report of another run on the same tree classed `unverified` and not
     red; an earlier run's red whose shard records a later run of the same tree replaced, classed
     `unverified`; a test name with ANSI escapes and one over 200 characters; and the `refused
     under fail` count turning into `disagree` once a green local run on T exists.

### Open decisions for the operator

1. Accept, amend or reject this amendment. Until it is accepted, `bh-u5qrn2` may land only with
   the default `local`, which changes no gate result.
2. Which keys, if any, go under `fail`, and at which entry. The recommended bar is in RR.5.
3. Whether `reproduce` is worth its own amendment once `fail` has run for a while.
4. Whether a per-column policy is ever needed. This amendment offers per entry and per key only
   (RR.1).
5. Whether `local` should also record a gate red's trust report and shard records, so that false
   reds at accepted columns are counted under `local` too (RR.5). That is a change to `local`'s
   record, though not to its gate result, so it is not part of this amendment's default.
6. Whether delta 3's by-run match lands with this amendment. It applies under every policy,
   `local` included, and amends the shadow report's definition of a red report: a report whose
   own run left no `fail` record is classed `unverified`, not red, even where an earlier run of
   the same tree, key and entry left one. If it is rejected, the shadow report keeps today's
   match, and the reds that `fail` records are still classed red by it.

### What this amendment does not decide

- Any value of `on_remote_red` or `on_remote_red_keys`. Both stay operator fleet config and
  default to `local`.
- The behaviour of a remote **green**, or of any condition of section 1.
- `reproduce`'s cap, its record, and its slot (RR.6), or the three `reproduce` acceptance rows of
  `bh-hjx8bo`, which are deferred (RR.6).
- Whether a gate red under `local` is recorded (open decision 5).
- The reader floors of `shadow_at` and `release_push` (RR.7).
- The leg condition that would let a leg-split key's red be decided ("Terms added").

## Amendment PE (accepted 2026-12-29) — a verified result is proof at every gate

**Status: Accepted** (operator, 2026-12-29). **Beads:** `bh-c996y0`, `bh-c1a5t4`, epic
`bh-u2wlpn`. **Amends:** condition 13; section 2 (the `finish` column and the bullets on it);
section 6, "Storage and reads"; section 8 (`accept_at`); section 11; S1B option B and F2; RX R2.
Every other rule stands.

**PE.1 The rule.** A result that passes every condition of section 1, for the same tree and the
same `cmd_hash`, is proof at any gate, wherever it ran and whichever gate asked for it. It
carries to a later tree when the impact receipt lists the key as unaffected. The tree and the
command identify the proof; the commit and the column do not. Unsigned, unfenced (unless exempt),
unverified-cache, `shadow` and partial runs are never proof, nor is an expired or revoked result.
A local red for the same tree and command wins, and so does a local red at a carry's source.

**PE.2 Carry from a result.** The source is an accepted record at the base tree, or at one of the
newest attested trees for the same command. It is verified again at every read and nothing is
stored, so it never chains, keeps the source's age, and stops counting when its record does.
F1 and R1 bind a run to its commit when it is recorded; a later read asks for the tree only.
F2 and R2 are struck.

**PE.3 Step 1: before the integration branch.** `check`, `submit` and `merge` read any accepted
result under PE.1. Set per trust entry: `share: true`. Default off.

**PE.4 Step 2: the integration branch.** `accept_at` may name `finish`. A merge onto the
integration branch may then stand on accepted results for the merged tree, and may send its keys
to a remote runtime. A run may be started at `submit` for the predicted merge tree. A result that
is missing, red or late gives way to a local run. `union` and `postland` send no remote run.
Condition 13 still requires a local landing and `work.validation` other than `loose`; "a local
run stands before the integration branch" no longer follows from it.

**PE.5 Bar for adding `finish`.** All of:

1. PE.3 on for at least 7 days and one release.
2. The hosted runner and the landing host run the same bd minor version.
3. At least 100 executed local and remote pairs per key for `stateful`, `root-composition` and
   `rust`.
4. 30 landings in a row with no remote-green, local-red pair. Each such pair needs a closed
   root-cause bead before the count restarts.
5. One rehearsal each of: result used, run waited for, remote red, timeout, `main` moved.

**PE.6 Residual risk.** With `finish` accepted, no process on this host need run a remote key on
a tree before it lands or before it is published. A false green, a difference between the hosted
and local environments, or a candidate that forges its own shard verdict can reach the
integration branch. A host setting may require a local run of the remote keys on R at release.

**PE.7 Rollback.** Remove `finish` from `accept_at` (step 2). Set `share: false` (step 1).

### What is built, and by which bead

- **Step 1** (PE.1 to PE.3, and `share` in PE.7): built by `bh-fy971z`.
- **Step 2a** (`finish` in `accept_at`, PE.4, for the merge of one bead): built by `bh-op1a3u`.
  No published config names `finish`, and none may before the PE.5 bar is met and the operator
  says so.
- **The local run of the remote keys at release** (PE.6): built by `bh-wzlj6i`, the host key
  `release.local_confirm_keys` (default empty). It proves the release commit, not its parent, by
  runs that execute on this host; see `docs/RELEASE-BUMP.md`, "The local confirm before the
  push".
- **Step 2b** (`predispatch`, runs sent at `submit`): built by `bh-l7z0dv`, off by default.
- **The report of the PE.5 pairs**: built by `bh-5la01g`. `union`, `postland`, `molecule`,
  `finish-exact` and `release-exact` read as before, and so does every gate at `finish` but the
  merge of one bead.
- **The other readers** (`bh-cm0sa6`) are listed below. None was changed.

### Step 1 as built

- `share` counts only under `mode: accept`, at a column in `accept_at`, for a key in
  `accept_keys`. A source of a carry is read from a sharing entry only.
- The sources are the receipt's base tree, then (with `work.gate.carry.high_water`) at most
  `work.gate.carry.max_roots` of the newest attested trees of the command, per key.
- A red is stricter than PE.1 asks. Any retained local run of the tree and command that ended
  red bars a shared result, whenever it ran; exit 75 is unknown, not red. So does a remote run
  that ended other than `pass`, as this host recorded it: a trust report of the tree and command,
  or an advisory shard record of the tree and key, signed or not. Either is asked of the head's
  tree, the base tree and the source's tree.
- So that a gate's red under `on_remote_red: local` is seen, a gate of a sharing entry stores the
  shard records of a key with a shard that did not pass in the advisory store (RR.7 stores none).
  That store keeps one record per tree, key and shard, so a later advisory ingest of the same
  shard replaces the red. A later advisory ingest of the tree and key with a different shard
  count also removes it.
- Unreadable history shares nothing and is named. A trust report or advisory record that cannot
  be read bars its own tree and key. A run manifest that cannot be read may be any tree's, so it
  bars every shared result of the hive while it is younger than `work.ledger_ttl`.
- Only records in this host's attested store are read.
- An older `bh` refuses the unknown `share` key, so the fleet reader guard floors it at 0.54.24:
  `bh config set --scope fleet` refuses to publish it while a reader it can see runs an older
  release. It does not see every host's version, so upgrade them all first.

### Step 2a as built

- **One caller.** `finish` is also the column of epic finishes, the `push-main` hook, the release's
  own runs, unions and any unknown target. So listing it accepts nothing by itself: the merge of
  one bead onto the integration branch passes an explicit mark to the evaluator, and every gate
  without it counts, reads and sends nothing at `finish`. A shared land, `work.landing: pr` and
  `work.validation: loose` count nothing either.
- `finish` in `accept_at` requires `submit`. A result recorded at `check`, `submit` or a merge
  into an epic branch is read for the exact merged tree. A result recorded at an exact column, and
  a carry, need `share: true` as in step 1.
- **A red runs here.** A key with a retained local red, or a remote run recorded as not passing,
  for the merged tree and command is run locally and not sent. A GitHub red in the wait gives way
  to the local run whatever `on_remote_red` says.
- **The wait.** `work.validation_trust.<entry>.merge_wait_seconds` (900) bounds it, counted from
  before the dispatch. Past it the run is cancelled and the key runs locally; the entry's
  circuit breaker is not charged. At most 900, to leave room under the 30 minutes after which
  another host treats a slot as stale; the local run and the release-lane wait have no bound, so
  the cap does not guarantee it. A value under the 300 seconds a
  dispatched run has to become visible can give up on a run that is not visible yet.
- **The merge slot is held** while the gate waits. Another merge of the hive does not queue
  behind it: it exits 1 at once with "could not acquire merge slot", for as long as
  `merge_wait_seconds` plus the local run. With `release.lane` on, the dispatch also waits for an
  in-flight release, inside the slot and outside the bound.
- **A commit that does not take the slot.** If something else commits to the integration branch
  during the wait, the local fallback tests the new tip, and a red there cannot roll the merge
  back: the tip holds work this merge did not make.
- **Fallback runs.** The keys whose remote run ends without an accepted result go together to the
  local side-by-side group (`work.validation_broker.engine: local`), so the slot is held for the
  longest of them, not their sum. Under engine `slots`, and for a key the engine cannot take, they
  run one at a time.
- **Stopping.** Ctrl-C, SIGTERM and SIGHUP unwind the gate, which cancels its runs and releases
  the slot. The merge commit stays on the integration branch, not validated, and the bead stays
  open, until `bh work merge` is run again. A cancel that fails (no network, expired login), and a
  killed process, are left to the next gate's pass over the route ledger, which cancels the run.
- The wrapper pushed to the validate ref carries the merge commit of the local integration
  branch before it is published.
- **A leaf bead only.** A plain `bh work merge <epic>` (no `--molecule`) is not refused, so the
  mark also asks that what lands is a bead that is not an epic, on its own bead branch, with no
  container branch. When that cannot be told, there is no mark.
- A local red recorded while the gate waits is checked again when the remote green arrives, and
  the key then runs here.
- An older `bh` refuses `finish` in `accept_at` and `shadow_at`, and the unknown
  `merge_wait_seconds`. The fleet reader guard floors all three at 0.54.24. An older `bh` that
  reads `finish` stops with a `ConfigError` on almost every command, `bh config set` included, so
  it cannot remove the value: one in a host config takes a hand edit, a fleet value an upgraded
  publisher or host.

### Step 2b as built

`work.validation_trust.<entry>.predispatch`, off by default, beside `finish` in `accept_at`
(`modules/work/application/predispatch.py`).

- **Which bead.** Only one whose merge would carry the one-bead mark: a leaf bead, landing onto
  the integration branch, `work.landing: local`, not shared, validated per key. Not an epic, a
  batch or a child of an epic.
- **The tree.** After submit's gate and review gate, the merge of the bead tip onto the integration
  branch is built in a scratch checkout with the land's own merge command. Its commit is kept at
  `refs/bh/predict/<bead>`. It runs no merge hook and signs nothing. A conflict sends nothing.
- **What is sent.** Only keys routed to an entry that itself has `predispatch`. The keys the merge's
  own gate would find pending for that commit, carried and proven keys left out, as `gate` jobs at
  `finish` on a `main-with-input` entry. No identity lock, no release-lane wait (a held lane sends
  nothing), no shadow. A key routing would place locally (the job limit, an unhealthy or refusing
  entry) is not sent. The workflow is unchanged. A send looks for no run: it makes one `gh workflow
  run` per request and records the run whose URL that prints, queued or not. Only a dispatch that
  timed out (or printed no URL) is recorded without a run id: a later ledger pass looks for it by
  its correlation id (at once, retired only after the dispatch window), and until then its jobs
  count toward `max_parallel`.
- **The ledger.** The request is kept `released`, `abandoned` and `predicted`: no orphan pass
  cancels it, and the pass that finds it finished puts each key through the seam at `finish`. An
  accepted result is kept in the attested store under the predicted tree, a red one as a report,
  and the validate ref is deleted. A key whose shards do not aggregate at the requested count is
  not offered to the seam. The circuit breaker is told the run's worst outcome. A finished run
  whose results or signed material cannot be downloaded is kept, with its ref, for a later pass,
  until the ledger's max age. A send runs no orphan pass and prunes no refs: its short budget is
  for the send, so a finished run holds its jobs until a gate that waits collects it.
- **Proof.** Only by tree. The merge's gate reads a record when the tree it wrote is that tree.
- **The wait.** Before the merge slot, `bh work merge` waits for a run of the tree `git merge-tree`
  says it will write, at most `merge_wait_seconds`, counted for a run sent ahead from when the merge
  starts waiting, not from its dispatch. What it spent counts against the same bound for anything
  the gate then sends; a wait that used all of it sends nothing and runs the keys locally. A run of
  another tree is cancelled. An interrupt of the wait merges nothing and leaves the run to the next
  `bh work merge`. After a wait that paused, the merge checks the bead's gates and approved head
  again before it takes the slot. As the gate does, it gives a run up after three failed polls in a
  row, or one failed fetch of a finished run. A merge with a validation override stops the bead's
  runs instead, and so does a group merge for its members, once its own guards passed.
- **Cancelling.** A resubmit with another tree, a bounce, an abandon and a merge whose tree is
  another cancel the run and delete its refs. Nothing is fetched there and the request is not
  forgotten: a run may already have finished red, so the next orphan pass ingests what it ran, and
  cancels a run whose cancel failed. Turning `predispatch` off stops nothing already sent: a
  finished run is still attested. A queued run is cancelled by its recorded id. A run of a
  timed-out dispatch that no lookup finds yet cannot be cancelled: its validate ref is deleted,
  and a later pass cancels it once found.
- **Rollback.** Remove `predispatch`. To drop `finish` as well, remove both together:
  `predispatch` without `finish` in `accept_at` makes the whole trust section refuse.
- **Submit** neither waits for a run nor fails because of a send. The `git` and `gh` calls of a send
  share 30 seconds; none starts once they are spent, and what was not sent runs at the merge. Ctrl-C
  during a send leaves the accepted submit standing. A send that fails is not counted by the circuit
  breaker: its short budget and the submitter's network are not the entry's health, and the gates
  that wait would lose the entry. Not bounded by the 30 seconds: the scratch checkout (with any
  checkout hook), the local reading of the keys, and the submit gate's own ledger pass.

### Who reads proof (`bh-cm0sa6`)

Every place that decides whether a key is already proven, what it reads, and whether it should
read a shared result. A reader "on `main`" reads at the `finish`, `finish-exact` or
`release-exact` column. There PE.3 shares nothing, with one exception: with `finish` in
`accept_at` (step 2a), the merge of one bead shares at `finish`.

| Reader | Reads today | Shared results |
|---|---|---|
| The gate evaluator (`selective_validation.run`): `check`, `submit`, `bh work review --run`, a merge into an epic branch | the local ledger, then the accepted reader | **Yes**, since step 1: `review --run` of a bead or batch branch reads at the `submit` column. A review of an epic branch reads at `finish` and shares nothing |
| The same evaluator at `finish` for the merge of one bead onto the integration branch (the gate marked `lands_bead`) | the local ledger; with `finish` in `accept_at`, also accepted remote results, and it may send a key and wait | **Yes** with `share: true`, only under the mark and never for a shared land. No other gate at `finish` accepts, shares or sends |
| `unproven_command`: a rerun of a land asking what still has to run | the evaluator itself, run dry | **Yes**, at the land's own column: an epic branch shares, `main` does not |
| `bh release attest --if-needed` on a `keys` hive (the bump run), on `main` | runs the evaluator at `finish`, which decides which keys still run; when every key is then green, records the full command green | **No.** Sharing at `finish` would make the attest refuse, since `attested_green` reads local verdicts only, and the `push-main` hook would fall back to the full gate. This is why `bh-op1a3u` limits remote results to the merge of a bead: this run is not marked |
| `keys_on_record`: a filter over the older commits a landing held | local verdicts | No. It only spares a dry gate on an older commit; a miss proves the newest commit or runs. A pass would close beads, and it gains next to nothing |
| `worktree_verify` and `land_proof`, for a gate that is one command | local verdict of the whole command | No. A shared result is of one key's command |
| `attested_green` in the release predicate (`release preview`, the preflight, the bump's parent check), on `main` | local verdicts; the preflight's R also `release-exact` records (RX.3) | **Not decided**; stays as today until the operator decides. Publishing would rest on a result it does not rest on today |
| The `push-main` hook (`check_push_main`, then `run_missing_keys`) and `just promote-staging` (`check_push_main`), on `main` | the same predicate and one local command verdict; the hook's missing keys run through the evaluator at `finish`, `promote-staging` runs none | **Not decided**, for the same reason; stays as today until the operator decides |
| `bh release await`, on `main` | the same predicate and one local command verdict; B's `release-exact` records under RX.6 | **Not decided**; stays as today until the operator decides. Its answer is "safe to push" |
| The release push and bump tree reads (RX.6, RX.7) | local verdicts and `release-exact` records, re-verified | No. The release's own rules on the exact commit stand |
| The `finish-exact` re-verification of a molecule's finish | local verdicts and `finish-exact` records | No. It is the `finish-exact` column, where PE.3 shares nothing |
| The catalog drift check, `work.always_run`, the carries of the local ledger | local runs only | No. They are local by definition, and a carried result is never a source |
| `scripts/release_seed_rust.py` (after a release push) | the local ledger: it skips a tree `rust` already ran for | Not a gate |
| The installed `pre-push` hook (`bh hive hook pre-push`) | the host lease, no verdict | Not a proof reader |
| `bh doctor`, `scripts/github_pair_report.py` | records, to report them | Not a gate |
| The Rust front end (`crates/`) | no verdict or attestation | Not a proof reader |
