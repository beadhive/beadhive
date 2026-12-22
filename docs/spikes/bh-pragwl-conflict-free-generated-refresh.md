# Spike `bh-pragwl` — can a refresh resolve generated-artifact conflicts with no human?

**Bead:** `bh-pragwl` · **Seat:** dev/mech · **Type:** research-only (no product code)
**Feeds decision on:** `bh-vzvy5c` (which artifacts go, which become build-time, and how the
rest merge without reconcile leaves); epic `bh-vlifoe`. Companion: `bh-y6kiac` (inventory).

> Operator decision (epic comment, 2026-12-22), not re-opened here:
> `docs/design/config-module-structural-metrics.json` stops being committed, and so does every
> guarded artifact with no reader that needs a pinned copy. Per `bh-y6kiac`, the two big files
> that stay committed are the config dependency ledger and the contract
> `src/beadhive/schemas/contracts/v2.0.0/inventory.json`. Metrics rows below are kept only
> because the replayed conflicts contain the file.

## Question

When a container refresh (main moved under an open container) conflicts only on generated
files that stay committed, can it resolve them with no human and no fix leaf? Three candidates:
(a) a git merge driver (`.gitattributes merge=<driver>`) that runs the generator on the merged
inputs; (b) a regeneration step inside `bh work refresh` before it aborts; (c) content that no
longer churns. Each must keep generated output checked, pass
`scripts/check_generated_evidence.py`, leave the validator digest path set alone (or say what
changes), and work for GHA / remote runs and `git merge-tree` probes.

Not asked: which artifacts stay committed (`bh-y6kiac` answered that).

## Method

- **Scratch clone.** `git clone --shared --no-checkout` of the hive clone into the session
  scratchpad (113 MB, deleted after the spike). A wrapper ran the bh-pragwl worktree's venv
  Python with `PYTHONPATH` set to the clone's `src/` and `packages/*/src`, so every generator and
  checker ran on the replayed tree's own code.
- **Replays.** Each recorded conflict was re-merged from its real parents. R1: bh-00n4zk.5,
  container `92b001e70` and main `fec0a3dc3`. R2: bh-rcpr76, parents of `cef218cdf`. R3:
  bh-jur4jg.3, parents of `fb221b19b`. R4: the bh-ecvn5w release-lane absorb `5d0c08387`.
  Corpus: `git merge-tree --write-tree --name-only <p1> <p2>` over every two-parent merge on
  `main` since 2026-12-01 (673 merges, 18 s). The 30 that conflict were classified by whether
  every conflicting path is generated.
- **Option (b) prototype.** A shell script did the following. Run `git merge`. For each unmerged
  path, run its generator on the merged worktree:
  `scripts/generate_contract_release.py --write` for `v2.0.0/`,
  `scripts/config_module_metrics.py` for metrics. For the ledger: take the upstream side, then
  run the default tightening run of `scripts/config_dependency_ledger.py`. Then `git add`,
  commit, and diff the tree with the recorded human resolution. After that, run
  `generate_contract_release.py --check`, `check_generated_evidence.py`, and the three
  "config evidence assertions" test files. Those tests ran with `pytest -o addopts=` and
  without the bwrap fence: the fence hides the borrowed venv path, so that one check reports
  `bwrap: execvp ... No such file` in this harness on every commit, including unmodified ones.
- **Option (a) prototypes.** First, a tiny repo to test the driver mechanics: undefined driver,
  `merge-tree`, linked worktrees, and where attributes are read from. Second, a driver for
  `inventory.json` that renders the release from the working-tree sources (R1). Third, a
  self-contained 3-way driver for the schema-4 ledger:
  [`artifacts/bh-pragwl/ledger_merge_driver.py`](artifacts/bh-pragwl/ledger_merge_driver.py),
  run on R2, R3 and a synthetic schema-4 conflict S1. S1 starts from main `75f1c5f10`. Side A
  admits `tests/test_config.py` 29 to 30 and a new file. Side B tightens the same entry to 28 and
  adds an adjacent new file.
- **Option (c).** The R1 replay was re-run with `v2.0.0/` held at the merge base on both sides
  (the "freeze `v2.0.0/` at release time" idea from `bh-y6kiac`). The in-memory candidate was
  then checked against `baselines/v2.0.0/` with
  `contract_release._published_compatibility_errors`.
- **Code read, nothing changed.** `worktree.refresh_container` (`src/beadhive/worktree.py:1316-1443`),
  `work_logic.refresh_epic_container` / `guard_container_refresh` / `_refresh_identity_errors`,
  `worktree_merge.merge_command` / `scratch_merge_no_ff` / the union tier (`try_merge_rebase`,
  `merge_with_union`), `contract_release.render_release` / `write_release` /
  `_validate_release_candidate`, `modules/work/domain/validator_digest.py`, and the
  `.github/workflows` checkouts.

## Evidence

1. **Conflicts on generated files are mostly only generated files, and all inventory conflicts
   are one line.** 30 merges since 2026-12-01 conflicted. 18 touch a generated file, and 12 of
   those conflict *only* on generated files: 8 inventory (7 with metrics), 3 ledger, 1
   `tests/harness/test_durations.json`. In all 11 inventory conflicts replayed (R1, R3, R4 and
   the 8 corpus merges), the conflicting row is the same: the `sha256` of
   `artifacts/config-v1.schema.json`. In every case the schema file itself auto-merged, and in
   all 11 its auto-merged bytes equal a fresh `render_release()` of the merged sources.
   (`fef37eb73` is a twelfth merge whose schema itself conflicted, beside hand-written files;
   `ff3788f1f` and `a9b9d52cf` also conflict on the inventory among many source files and were
   not replayed.)
2. **(b) reproduces the humans exactly.** R1: `git merge` plus two generator runs (3.2 s for the
   contract) gives a tree byte-identical to `3073afb00`, the reviewed landing of the whole
   bh-00n4zk.5 leaf. That leaf therefore contained nothing but this regeneration.
   `generate_contract_release.py --check` is current; `check_generated_evidence.py` passes 12 of
   13 checks, and the thirteenth (the fenced evidence tests) passes unfenced (14 passed).
   Corpus: the same script resolves all 8 other generated-only inventory/metrics conflicts, and
   `--check` is current in all 8. In 4 of them the result is byte-identical to the recorded
   absorb merge. In the other 4 (`33194c6f0`, `477a1bf93`, `e932277d6`, `2145c81ca`) the
   recorded human merge was itself stale: in this harness it fails `--check` with
   `inventory.json: generated bytes drifted`. A later "regenerate" commit (`70ac438df`,
   `2eacb5996`, `dee2ef3d6`, `cb8342480`) fixed it, and the regenerated paths equal those
   commits byte for byte. So humans needed two commits where the generator needs one run.
   The full `check_generated_evidence.py` run on the 8 corpus results: see item 11.
3. **(a) cannot regenerate a file derived from another path.** A merge driver receives only
   `%O %A %B %P`: three temp copies of one path. The R1 prototype rendered the release from the
   working tree. Under `git merge` (ort writes the worktree only at the end), it wrote ours' hash
   `sha256:32628ed8...`. Under `git merge-tree` from a checkout at main, it wrote main's
   `sha256:635e02d0...`. The correct value is `sha256:4af8f9fa...`. Both times git reported the
   inventory path clean, and `--check` then failed with `inventory.json: generated bytes
   drifted`. The conflict became a silent wrong answer, which is worse than a conflict. The
   metrics file has the same shape (derived from `src/beadhive/modules/config/**`).
4. **(a) driver mechanics** (git 2.55.0, tiny repo):
   - A `merge=<name>` attribute whose driver is not configured falls back to the normal text
     merge (rc 1, ordinary conflict). Hosts without the driver behave exactly as today.
   - `git merge-tree --write-tree` runs a configured driver, from `.git/config` and also from a
     transient `git -c merge.<name>.driver=...`. The result tree equals `git merge`'s (S1).
   - `git merge-tree` reads `.gitattributes` from the invoking checkout's working tree, not from
     the merged commits. From a checkout without the attribute, the driver did not run (rc 1),
     even though both sides carried it. `--attr-source=<rev>` made it run. A probe run from the
     hive clone sees whatever `.gitattributes` the clone's checked-out branch has.
   - Linked worktrees share `.git/config`, so a driver configured in the hive clone reaches
     every bh worktree. Nothing installs it on a fresh clone, the Mac, or a GHA runner.
   - GHA never merges. `validate-dispatch.yml` and `validate.yml` run `actions/checkout` of the
     pushed commit. Merge-result probes build `git merge-tree` locally and push the merged commit
     to a `validate/*` ref. Drivers matter only on the host that builds the merge.
5. **(a) is sound for a file-local format: the schema-4 ledger.** The ledger artifact merges from
   the three versions alone. Importer lists take the union. Patch-point maxima take
   `max(ours, theirs, ours + theirs - base)`. Every other key is a plain 3-way merge. On S1, plain
   git conflicts, while the driver merges cleanly under `git merge` and under `git merge-tree`
   (identical trees). The result is `tests/test_config.py: 30` with both new entries;
   `config_dependency_ledger.py --check` is OK (`config_patch_points 405/408`) and
   `test_dependency_ledger.py` passes (10 passed). Every value comes from a reviewed side, so no
   unreviewed raise lands. Headroom left by a union is dropped by the next default tightening
   run. On R2 and R3 the driver bails (`base is not schema 4`) and writes ordinary
   `git merge-file` markers.
6. **(c) for the ledger already happened.** bh-j926ql (`1a0c7afd2`, 2026-12-21 06:34) replaced
   schema 3 (every patch point by line number, rendered byte for byte) with schema 4 (ceilings,
   one entry per line). The 5 ledger conflicts before it are all schema 3 (`affb64b8a`,
   `21ac0d97a`, `71907e8ce`, `ff3788f1f`, `a9b9d52cf`). After it there were 2: R2 and R3, where
   one side still carried schema 3 (the migration itself). No schema-4 against schema-4 ledger
   conflict has happened yet. The ledger's remaining exposure is two sides editing the same or
   adjacent ceiling line: S1.
7. **R2 under (b).** Taking main's (upstream) ledger and running the default tightening run gives
   output byte-identical to the recorded `cef218cdf`. `--check` is OK at 94/94, 5/5, 206/206,
   29/29 and 404/404, and the evidence tests pass (14). This works only because the container
   side admitted nothing new. If it had, the check goes red and the tier must abort (fail
   closed), because "take upstream" drops the container's reviewed raise. The schema-4 3-way
   rule (item 5) avoids that.
8. **Mixed conflicts still need a human.** R3 also conflicts on the hand-written
   `tests/unit/modules/config/test_dependency_ledger.py`. R4 conflicts on
   `src/beadhive/validation_records.py`. No option resolves source.
9. **(c) for the contract: freezing `v2.0.0/` removes the conflict but breaks today's check.**
   With `v2.0.0/` held at the base on both sides, R1 merges cleanly for every contract path, and
   the in-memory candidate has 0 compatibility errors against `baselines/v2.0.0/`. But
   `generate_contract_release.py --check` fails (`inventory.artifacts[5].sha256: generated
   metadata drift`, `inventory.json: generated bytes drifted`). `validate_release` requires the
   committed directory to equal the live projection
   (`_validate_release_candidate`, `contract_release.py:1232-1268`). Freezing therefore changes
   what the packaged contract means between releases, plus the gate, the release recipe and the
   tests; it is not a mechanism change.
10. **Where (b) plugs in, and what guards it.**
    - Refresh: `worktree.refresh_container` runs `git merge` in the seat worktree. On non-zero it
      lists `--diff-filter=U` paths and runs `git merge --abort` (`worktree.py:1408-1441`). The
      regeneration step fits between those two calls. Index stages `:1:`/`:2:`/`:3:` are still
      present there, so file-local resolvers (the ledger rule) can run without any git config.
    - Refresh-bubble audit: `_refresh_identity_errors` / `guard_container_refresh` check only the
      bubble's subject (`_REFRESH_BUBBLE`) and parents, never its content
      (`work_logic.py:492-591`). A bubble carrying regenerated bytes keeps the audited shape.
    - Prior art: `bh work merge` already has the same tier for append-only files. With
      `work.conflict.union_globs`, it merges only when every conflicted path matches, uses a
      transient `.git/info/attributes`, revalidates, and rolls back on red
      (`worktree_merge.py:302-372`, `docs/WORK.md` "Union tier").
    - Finish-exact: `scratch_merge_no_ff` and the real land share `merge_command` so that the same
      inputs give the same tree (trust ADR S1B/S5). A refresh-only tier does not touch that
      command.
    - Validator digest: `VALIDATOR_TOOLING_PATHS` (`modules/work/domain/validator_digest.py`)
      lists the validate-setup action, `validate-git.yml`, the toolchain/isolation/runner scripts
      and the verdict and attestation writer modules. It does not include `worktree.py`,
      `worktree_merge.py`, `work_logic.py`, config modules, `scripts/config_dependency_ledger.py`,
      `contract_release.py` or `.gitattributes`.
11. **(b) full check over the corpus, with controls.** `check_generated_evidence.py` on the 8
    regenerated corpus trees reports no failure in 4 (`76343b59e`, `02487807e`, `33194c6f0`,
    `d417bdab3`). The other 4 failures are not caused by the merge:
    - `attest catalog snapshot` (`e932277d6`, `bbddba686`) and `native impact map`
      (`2145c81ca`) compare the committed snapshot with this host's live `work.attest`
      catalog. The recorded human trees fail the same way (`e932277d6`, `dee2ef3d6`,
      `bbddba686`, `cb8342480`).
    - `config dependency ledger` (`477a1bf93`, 2026-12-1x, schema 3) was stale after a *clean*
      textual merge: line numbers shifted. The human fixed it in the follow-up `2eacb5996`. Also
      running the ledger generator, although the ledger did not conflict, reproduces
      `2eacb5996`'s generated paths byte for byte, and `--check` is OK. Schema 4 has no line
      numbers, so this kind of staleness is gone. But it shows the tier should check (and if
      red, regenerate) every configured entry, not only the conflicted paths. A clean merge
      can also leave a derived file stale.
    - The evidence tests (unfenced, 9 tests at those commits) pass on 7 of the 8 regenerated
      trees. On `477a1bf93`, with only the conflicted paths regenerated, 1 failed and 8 passed;
      with the ledger regenerated too, all 9 pass.

## Verdict — **GO**

A refresh can clear these conflicts with no human, but only through **(b)**. A regeneration tier
in `bh work refresh` resolved every generated-only conflict replayed (R1, R2 and 8 more):
byte-identical to the final human resolution, generator `--check` current, no fix leaf. Pure
**(a)** is a NO-GO for the contract inventory: a driver sees one path, so it silently writes a
stale hash. It is a GO only for the file-local ledger, and the same rule runs inside (b) with no
per-host git config. **(c)** already removed the ledger's line-number churn (schema 4); freezing
`v2.0.0/` would remove the inventory churn but changes contract semantics, so it is a decision,
not this mechanism. Mixed conflicts (source plus generated) still need a human.

### Outcome table

"Check passes" means `generate_contract_release.py --check` / `config_dependency_ledger.py
--check` plus `check_generated_evidence.py` (its fenced evidence tests run unfenced, see Method).
Metrics rows are moot after the operator decision; they are recorded because the conflicts
contain the file.

| Replay | Option | Clean merge | Human needed | check_generated_evidence passes | Notes |
| --- | --- | --- | --- | --- | --- |
| R1 bh-00n4zk.5 (`92b001e70` + `fec0a3dc3`): inventory + metrics | (a) driver | y (git: clean inventory; metrics still conflict) | y | n | inventory driver writes ours' hash `32628ed8` (git merge) or main's `635e02d0` (merge-tree), not `4af8f9fa`; `--check`: generated bytes drifted (Evidence 3) |
| R1 | (b) refresh regen | y | n | y | `contract --write` + metrics; tree byte-identical to the reviewed `3073afb00`; 12/13 checks plus 14 evidence tests |
| R1 | (c) metrics gone + `v2.0.0/` frozen | y | n | n (today) | clean, 0 compatibility errors vs `baselines/v2.0.0/`; today's `--check` reports drift, so the checker, release step and tests must change (Evidence 9) |
| R2 bh-rcpr76 (`cef218cdf` parents): ledger schema 3 vs 4 | (a) driver | n | y | - | driver bails: `base is not schema 4`; textual markers |
| R2 | (b) refresh regen | y | n | y | take upstream + tighten; byte-identical to `cef218cdf`; fails closed if the container had admitted a raise (Evidence 7) |
| R2 | (c) schema 4 | n | y | - | this conflict *is* the schema-4 migration; after it, line-number conflicts cannot occur (Evidence 6) |
| R3 bh-jur4jg.3 (`fb221b19b` parents): ledger 3 vs 4, inventory, metrics, `test_dependency_ledger.py` | (a) driver | n | y | n | ledger bails (schema 3 side); inventory driver stale; hand-written test conflicts |
| R3 | (b) refresh regen | n | y | - | not eligible: a non-generated path conflicts, so the tier aborts as today |
| R3 | (c) | n | y | - | the test-file conflict is source |
| Corpus: 8 generated-only inventory/metrics merges (`76343b59e`, `02487807e`, `33194c6f0`, `d417bdab3`, `477a1bf93`, `e932277d6`, `bbddba686`, `2145c81ca`) | (a) driver | y (git) | y | n | same flaw as R1: the hash is from one side |
| Corpus (8) | (b) refresh regen | 8/8 y | 8/8 n | y: contract `--check` current 8/8; 4/8 all checks green; 3/8 fail only the host-catalog checks that the recorded human trees fail too; 1/8 (schema 3) needs the ledger generator too, then green | 4/8 byte-identical to the recorded merge; 4/8 equal the later "regenerate" commit, because the recorded human merge was itself stale (Evidence 2, 11) |
| Corpus (8) | (c) `v2.0.0/` frozen | y | n | n (today) | as R1 (c) |
| R4 bh-ecvn5w release lane (`5d0c08387`): inventory, metrics, `validation_records.py` | (a) / (b) / (c) | n | y | - | source conflict; (b) could still regenerate after the human resolves the source |
| S1 synthetic schema-4 ledger: same and adjacent ceiling lines | none (plain git) | n | y | - | today's behaviour |
| S1 | (a) driver, or the same rule inside (b) | y | n | y (ledger `--check`, `test_dependency_ledger.py` 10 passed) | `git merge` and `merge-tree` give identical trees; `test_config.py` 30 and both new entries, 405/408 headroom |
| S1 | (c) further redesign | - | - | - | none needed: schema 4 is already one ceiling per line |

## Recommendation

`bh-vzvy5c` should plan one implementation molecule for the two keepers. It should be a
**regenerate tier in `bh work refresh`**, modelled on the union tier. A pure merge driver is out.

1. **Tier behaviour** (in `worktree.refresh_container`, after its `git merge` and before it
   commits the bubble or runs `git merge --abort`):
   - On a conflict, run only if *every* unmerged path matches a configured regenerate entry
     (otherwise abort, as today).
   - Run the file-local resolvers first: the ledger 3-way rule, reading index stages `:1:`,
     `:2:` and `:3:`.
   - Then run the whole-tree generators in their configured order on the merged worktree.
   - `git add` the paths. Refuse if any path outside the configured globs changed, or if any
     unmerged path remains.
   - Run each entry's check command, for every configured entry and not only the conflicted
     ones (Evidence 11: a clean merge can leave a derived file stale). This means the refresh
     merges with `--no-commit`, so a stale entry can be regenerated into the same bubble. Red
     after regeneration means `git merge --abort` and today's warning (fail closed).
   - Commit with the unchanged subject `chore(merge): refresh <branch> from <upstream>`, and name
     the regenerated paths in the commit body.
2. **Files to change:**
   - `src/beadhive/worktree.py`: `refresh_container` calls the tier. Its `ContainerRefresh`
     outcome gains a `regenerated` status.
   - `packages/beadhive-worktrees/src/beadhive_worktrees/application/merge_tiers.py` (beside
     `all_union_eligible` / `union_attributes_text`): add eligibility and the resolver runner.
   - `src/beadhive/config_work_settings.py`, `src/beadhive/config_consumer_ports.py:105` and
     `src/beadhive/modules/config/contracts.py`: a new key, for example
     `work.conflict.regenerate`, a list of `{paths, run, check}` entries, default `[]`
     (opt-in).
   - Then regenerate `v2.0.0/artifacts/config-v1.schema.json` and `inventory.json` once, and
     update `docs/CONFIGURATION.md`, `docs/WORK.md` (a "Regenerate tier" section beside "Union
     tier") and `src/beadhive/templates/config.example.yaml`.
   - `scripts/config_dependency_ledger.py`: add `--merge BASE OURS THEIRS` (the rule from the
     spike artifact, bailing on any schema other than 4), so the format and its merge stay in
     one file.
   - Tests: `tests/test_work_container_refresh_int.py` (generated-only, mixed, red check, and
     out-of-glob change cases), and ledger merge unit tests next to `test_dependency_ledger.py`.
   - Operator hive config (not code): two entries.
     - `src/beadhive/schemas/contracts/v2.0.0/**`: run `uv run python
       scripts/generate_contract_release.py --write`, check `... --check`.
     - The ledger: run its `--merge` resolver, check `... --check`.
3. **Trust and validator-digest impact: none required.**
   - No file in `VALIDATOR_TOOLING_PATHS` changes. The validator digest is unchanged, so no
     `validator_digests` allow-list update is needed.
   - GHA and remote runs are unchanged: they never merge, and they validate the refreshed commit
     with the same `--check` keys as any commit.
   - The commands come from operator config, like `validate` commands and `union_globs`. A branch
     cannot inject one; the command runs the merged tree's scripts, as validation already does.
   - Review rule: regenerated bytes are not hand-reviewed, just as today's mechanical refresh
     merge and union tier are not. bh runs the generator's `--check` before it commits, and later
     gates repeat it: the `generated-evidence-check` precheck, `architecture-structural-check`
     and `wire-schema-compat` at submit, merge and finish (the precheck where
     `work.validate.precheck` names it). The molecule review sees the net diff.
   - The refresh-bubble audit is subject and parent only, so it is unaffected.
   - Finish-exact S1B/S5 is unaffected while the tier stays out of `merge_command`.
4. **Scope limits to state in the molecule:**
   - Leaf-onto-container merges (`try_merge_rebase`) can reuse the tier after the union tier as a
     second phase. If they do, the step must apply identically to `scratch_merge_no_ff` and the
     land (S5).
   - Merge-result probes (`git merge-tree`) still show the conflict until the container is
     refreshed. Refresh first, then probe.
   - Mixed conflicts stay human.
   - `tests/harness/test_durations.json` (1 generated-only conflict) is a union or regenerate
     candidate for the same config.
5. **Not recommended now:** a committed `.gitattributes` with a custom driver. It needs per-host
   git config that fresh clones, the Mac and GHA lack. `merge-tree` reads attributes from the
   invoking checkout. It cannot do the inventory (Evidence 3). If one is still wanted for
   hand-run merges of the ledger, pass it transiently (`git -c merge.bh-ledger.driver=...` plus
   a transient `.git/info/attributes`, the union tier's pattern), never as persistent config.
6. **For the decision bead, optional:** freeze `v2.0.0/` and regenerate it in the release bump.
   - Benefit: it removes the only conflicting inventory row (Evidence 1) and most of the 59
     `v2.0.0/` commits since 12-01.
   - Cost: `validate_release` splits into integrity plus in-memory compatibility on every gate,
     and currency at release. The release recipe gains a generate-and-commit step. Tests change:
     `tests/test_contract_release.py`, `tests/unit/modules/config/test_schema_artifacts.py`,
     `tests/test_contract_release_evidence.py`. `docs/CONTRACT-SCHEMA-RELEASE.md` changes. The
     packaged contract lags the code between releases.
   - It composes with the tier above (fewer firings), but it is a contract-semantics decision,
     not part of this mechanism.
