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

**Green only.** A remote red, `error` or `vacuous` verdict is never an attestation, and it
never blocks. The boundary treats K as having no remote verdict and runs it locally, so a
genuine red is still found, by the local run. Blocking on a remote red would let a host-coupled
failure on the runner (`bh-q442v` E5) refuse a tree that is green on the factory.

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
- **`finish` is never remote under this ADR.** It is the local run that the argument above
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
| `cache` | `{mode: none \| restore-verified \| restore-unverified \| save, entries: [{key, exact: bool, manifest_sha256 \| null}]}` | what this job did with the cache; `restore-verified` only for exact-key restores whose digest matched a signed seed manifest (condition 9), checked from the tooling checkout before candidate code ran |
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
| `cache` | `{signer: none, shards: [{index, mode, manifests: [64 hex]}]}` | first-hand for the signer, relayed for the shards | signer `none`; each shard `none`, or `restore-verified` with every manifest digest one the verifier can check against a seed-run signature (condition 9) |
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
                                   # empty: only cache none
    factory-gitea:                 # a hypothetical gitea-act routing entry
      type: gitea-act
      mode: off
      pins:
        public_key_sha256: ""      # the signing service's key
        runner_labels: []
        image_digests: []
        runner_versions: []
```

The dispatch shape is not a trust field. It is the routing entry's `dispatch`, and `counts`
reads it from the entry it is passed: only `main-with-input` can count (section 2).

- **`off`.** Today's behavior, byte for byte. Attested records, if any exist, are ignored.
  Setting `mode: off`, `accept_at: []` or `accept_keys: []` is the rollback.
- **Refusals.** `problems()` on the global section refuses, loudly: a column outside
  `[submit, merge]` in `accept_at`; `local` as a `type`; a `seed_identity` equal to
  `identity`; and any `work.validation_trust` value set in a per-hive or host layer. Per hive,
  on the effective config, it refuses a name match with a different `type` (above). A name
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
| A verdict replayed at a stricter boundary | the column filter on reads, exact-tree reuse and carries (sections 2 and 6) |
| A validation whose target is the integration branch under a non-`finish` phase string: a standalone bead's `merge` onto `main`, a batch `merge --group` onto `main` (phase `merge`, no main flag), a top-level `bh work finish` (phase `molecule`), union or `postland` on `main` | the column is the target's, so it is `finish`: the attested source is never consulted and the key runs locally (Terms; section 6, "The code gap this names") |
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
| A remote red | never blocks; the key runs locally (section 1) |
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
