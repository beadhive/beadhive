# Spike `bh-c996y0` — broker-trusted verdicts: carry and aggregation that ignore the runtime

**Bead:** `bh-c996y0` · **Parent:** `bh-0wkdo2` · **Seat:** `dev/b540-spike` · **Type:** research
only (this document; no product code) · **Feeds:** the operator decision on `bh-0wkdo2`, then (on
GO) an implementation molecule through `/bh:replan`.

The bead's design names the file `-release-exact-carry.md`; its acceptance table names
`-broker-trusted-carry.md`, and the operator direction of 2026-12-20 (comment on both
`bh-c996y0` and `bh-0wkdo2`) widens the question from the R -> B carry to producer-agnostic
carry and aggregation. The acceptance table governs, so this is the file.

Every `file:line` citation below was read on `main` at `2b17c379f` (v0.53.1). ADR citations are
`docs/design/remote-verdict-trust-adr.md` (the trust ADR) unless another file is named.

## Question

The operator's direction: *the validation broker is the trust boundary.* When a job for a key
runs, the broker records which runtime executed it, where the result was delivered, and whether
it trusts that runtime's result. Once the broker has accepted a result it is a first-class
verdict: receipt carries, high-water carries, R -> B release carries and the gate's aggregation
use it the same way whatever runtime produced it. Until every runtime has a secure identity, an
explicit, opt-in, loudly-warned "always trusted" setting per runtime is acceptable.

So the spike asks:

1. **Where do the code paths branch on local vs remote today?** (the local ledger vs the
   attested store, R1/R2, F1/F2, "not recorded in the local ledger", "remote attestation reused"
   vs "carried via receipt").
2. **What broker record** would carry the runtime, the delivery and the trust decision, and where
   does it live?
3. **What does the insecure always-trusted option look like**, consistent with
   `hq.authority_mode: trusted`?
4. **The R -> B release carry, measured:** which keys does a version-only bump invalidate; how
   much of B's GitHub run would a carry remove; what could a version-only change break that R's
   proof misses, and is any of it caught elsewhere (release.yml, the extras smoke, the install
   matrix)?
5. **What ADR amendment** replaces R1/R2's remote exceptions with "a broker-accepted verdict
   carries and aggregates like any other"?

## Method

- Read every reader and writer of a validation verdict: `validation_ledger.py`,
  `validation_records.py`, `selective_validation.py`, `release.py`, `prepush.py`,
  `bootstrap/attested_validation.py`, and under `modules/work/`: `application/attested_store.py`,
  `application/trust_policy.py`, `application/validation_router.py`,
  `application/route_ledger.py`, `contracts/trust_seam.py`, `domain/landing_boundary.py`; and
  `modules/config/contracts.py` for the trust config.
- Read the trust ADR's section 2 (`:325-345`), section 6 (`:456-533`), Amendment S1B's F1/F2
  (`:1212-1223`), and Amendment RX in full (`:1655-2188`), especially R1/R2 (`:1788-1803`),
  RX.7 (`:1979-2001`) and RX.9 (`:2040-2071`); and the Attested Green ADR's trust model and
  Amendment 1 (`docs/design/attested-green-adr.md:219-234`, `:420-437`).
- Read the last two releases' records, read-only: the B-run logs and run records under the
  repo-private release root (`.bh/release/release-exact/release-<12 hex>.{log,json}`), the
  release-push record, and the local verdict, carried and attested stores under
  `<git-private>/validation/` for each R and B tree, mapping each `cmd_hash` to its key through
  the run manifests' `command`.
- Pulled job-level timings for the R and B GitHub runs with `gh run view <id> --json jobs`, and
  the `release` workflow's run times with `gh run list --workflow release.yml`.
- Read the eight legacy bump-gate logs kept under `.bh/release/bump-gates/` (September 2026) for
  any bump tree that went red where its parent was green.
- No product code was run beyond `bh` read verbs, `git` and `gh` reads. Nothing was written to
  any hive store, HQ or fleet config.

## Evidence

### E1 — What the release-metadata receipt marks unaffected today

`_release_metadata_receipt` (`release.py:243-309`) returns a receipt only for the exact shape of
a release bump: the changed paths are the Python release files plus an optional `server.json`
and the Cargo pair, both or neither (`release.py:95-104`, `:261`); `server.json` moved only its
version fields and names the new version (`:263-264`, `:206-240`); `pyproject.toml` and `uv.lock`
differ only in the project's own version (`:265-282`, helpers `:116-132`); Cargo moved only
`[workspace.package] version` and the in-step workspace members of `Cargo.lock`, and the crate
version equals the pyproject version (`:283-286`, `:143-203`). Any doubt returns `None`, and the
bump tree then takes the normal route.

When it does return, it **invalidates `docs` only** and marks every other key unaffected
(`release.py:289-297`: `invalidated = ... name == "docs"`, `unaffected = ... name != "docs"`).
The bead guessed `rust` and the package keys would be invalidated through the Cargo and
pyproject versions; they are not. The receipt's argument is the shape check itself: if the only
change is a lockstep version string, no key but `docs` (the changelog) is affected.

The receipt does not care who produced R's verdicts. It is consumed by the ordinary carry path
(`selective_validation.py:1853-1867`), whose source must be a **local current** verdict at R
(`validation_ledger.py:1126-1133`). That is the whole of the producer asymmetry at the R -> B
step: the receipt is producer-agnostic; the carry is not.

### E2 — The last two releases, measured

Release keys (11): `architecture-contracts`, `bd-cli`, `demos`, `docs`, `hq-storage`,
`integration`, `packages`, `root-composition`, `rust`, `stateful`, `unit`.

**v0.53.0** (B = `15a835e31`, tree `a504ddb4`; step 2 off, `release-exact` in shadow). B's local
gate carried five keys from R by the release-metadata receipt with **no run on B**:
`unit`, `architecture-contracts`, `integration`, `stateful`, `root-composition` (carried records
under `validation/carried/a504ddb4…/`, backend `release-metadata`, source tree `1268daf4`). It ran
`rust` locally (11 min 09 s, 23:54:01-00:05:10Z), `packages`, `bd-cli`, `docs`, `hq-storage`,
`demos`; wall about 12.3 min from the precheck to the last key. B's remote run was a shadow
(`release-15a835e318ef.log`: "0 of 11 release key(s) attested remotely").

**v0.53.1** (R = `1078ce44b`, tree `2a30219c`; B = `2b17c379f`, tree `b7fe19cf`; step 2 on).

| Tree | Key | Source of its proof |
|---|---|---|
| R | `unit`, `architecture-contracts`, `docs`, `demos` | local current |
| R | `rust`, `packages`, `bd-cli`, `hq-storage` | local carried (from `a504ddb4`, the v0.53.0 B tree) |
| R | `rust`, `integration`, `stateful`, `root-composition` | `release-exact` attestation, gh-actions run `50582878754` |
| R | `stateful`, `root-composition` | also `finish-exact` attestations, run `50569517460` (R is the finish merge M) |
| B | `unit`, `architecture-contracts`, `demos` | carried from R by receipt (R had a local current verdict) |
| B | `rust`, `integration`, `stateful`, `root-composition` | B's own `release-exact` run `50584719763` |
| B | `docs` | ran locally (invalidated by the receipt), 25 s |
| B | `packages`, `bd-cli`, `hq-storage` | ran locally, 31-66 s each in parallel: R held only carried verdicts, and carries never chain |
| B | precheck `generated-evidence-check` | ran locally, 46 s |

B's own remote run (`release-2b17c379f751.log`): "4 of 11 release key(s) attested remotely
... integration, root-composition, rust, stateful". Those are **exactly** the four keys R already
held `release-exact` attestations for. B's run proved nothing R had not; it existed only because
the carry cannot take a remote source (R2, and `validation_ledger.py:1126`).

GitHub timings (`gh run view --json jobs`):

| Run | Commit | Wall | Jobs | Runner-minutes | Critical path |
|---|---|---|---|---|---|
| `50582878754` | R `1078ce44b` | 12 min 18 s (04:51:28-05:03:46Z) | 22 | 113.9 | `rust-1-of-1`, 11 min 16 s |
| `50584719763` | B `2b17c379f` | 12 min 15 s (05:12:42-05:24:57Z) | 22 | 110.6 | `rust-1-of-1`, 11 min 19 s |

The v0.53.1 timeline: `cz bump` 05:12:17; B's run fired 05:12:42 and ended 05:24:57; B's local
half (precheck, `docs`, `packages`, `bd-cli`, `hq-storage`) ran 05:33:58-05:36:09; the
release-push record was armed at 05:37:23 (`<git-private>/release/release-push.json`, `at`);
`release.yml` for v0.53.1 ran 05:38:44-05:50:32. So in this release the operator's own gap
between `just bump` and `just release` (about 16 min, inferred from B's catalog-drift verdict at
05:28:19Z, the first read `just release` makes) hid B's run: it was off the wall-clock
critical path, but not off the runner bill. `release_push_prepare` waits for B's run when it is
still going (`release.py:1440`, `_await_remote_run` `:1324-1353`, timeout 3600 s at `:1390`), so
a `just release` typed straight after `just bump` waits up to its full 12.3 min.

### E3 — What a version-only change has actually broken

The eight legacy bump-gate logs under `.bh/release/bump-gates/` (2026-09-13 to 09-21, the full
`just check-all` on each bump tree) hold **two reds on a bump tree**:

- `14f005f8…/gate.log:340-382` (2026-09-13) and `2592b8d7…/gate.log:267-309` (2026-09-14): the
  same failure, `tests/test_modularization_closeout.py::test_current_candidate_artifact_digests_are_reproducible`,
  `AssertionError: pyproject.toml` — a test that pinned the **sha256 of `pyproject.toml`'s
  bytes**. The version bump changed the bytes; every other test passed. R's proof could not have
  caught it, a receipt carry would have hidden it, and only a run on B found it. Both bumps were
  recovered (their commits are no longer in the repository). The test was retired by
  `b25925586` ("retire checked proof artifacts").

The class is still present, in smaller form. Today 36 test functions in 16 files under `tests/`
declare a read of a release-metadata file through `@pytest.mark.reads_repo(paths=[...])`
(`pyproject.toml`, `uv.lock`, `Cargo.toml`, `Cargo.lock`, `CHANGELOG.md`, `server.json`), and
`crates/beadhive/tests/native_version.rs:1-20` asserts the lockstep of `bh --version`, the crate
version and `pyproject.toml`. Code also compares the running version with thresholds
(`hq_sql_runtime.py:89-114`, `process_versions.py:79-82`), so a bump that crosses a threshold a
test fixture assumes could flip that test. None of these is a hash pin today, but each is a
test whose answer may depend on the version string.

**Important: this residual is not new and not remote.** At v0.53.0 the receipt carried
`integration`, `stateful` and `root-composition` from R's **local** verdicts to B, and nothing
ran them on B before `main` and the tag left the factory (E2). Today the exposure exists for
every release whose R was proven locally; B happened to get a run of the heavy keys at v0.53.1
only because R was proven remotely. That run is coverage by accident of the producer, not by
design.

### E4 — What already guards a version-only change, and when

| Guard | Runs on | When | Catches |
|---|---|---|---|
| The receipt's shape check (`release.py:243-309`) | R -> B diff | `just bump`, before any run on B | a half-moved bump: versions out of lockstep across pyproject, `uv.lock`, Cargo and `server.json`; lock drift beyond the self-version rows; a non-version edit in a release file. Any of these voids the receipt, so every key runs |
| The bump hook (`scripts/prepare-release-version.sh`) | B as it is written | `cz bump` | `sync-mcp-version.py`, `sync-shim-version.py --tag`, `cargo update -p beadhive --offline` |
| `docs` key on B | B | `just bump` / `just release` | the changelog (always invalidated, `release.py:290`) |
| The always-run set (`validation_ledger.py:31-38`) | every tree hit | every reuse | tests that read git metadata (tags, `git describe`); producer-agnostic already |
| `release_transaction.py verify` (`scripts/release_transaction.py:114-140`) | B and its tag | `just release` | project version equals the pin; signed annotated tag on HEAD |
| `release.yml` `build` (`.github/workflows/release.yml:64-145`) | exact tag B | after the tag is pushed, before PyPI | `sync-mcp-version --check`, `sync-shim-version --check` (wheel, crate and wire agree), `uv build`, `twine check --strict`, `import beadhive` + `bh --version` from the wheel, the bare/`[github]`/`[xtdb]` extras smoke, the measured digest |
| `release.yml` `shim-build`, `shim-smoke`, `crate-dry-run`, `verify` (`:165-322`, `:415-517`, `:649-683`, `:603-648`) | exact tag B | same | per-target archives and platform wheels, install smoke, `cargo publish --dry-run`, artifact attestations |
| `publish` needs all of the above (`release.yml:684-693`) | — | — | nothing reaches PyPI unless the exact-B packaging jobs pass |
| `install-matrix.yml` (header `:1-24`) | the published release | after `release` completes | installer, brew and binstall on three targets |

So **packaging, version parsing and lockfile drift** are caught on the exact tree B: the receipt
refuses an out-of-step bump before anything runs, and `release.yml` rebuilds, smokes and
dry-runs from the exact tag before PyPI. Their limit is timing: `release.yml` runs after the
tag and `main` are public, so a failure there costs a patch release, not a `bh release
recover`. What **no** guard covers on B is the E3 class: test logic that reads the version or
the release files' bytes. Only a run on B covers it, and today that run happens only when R's
proof was remote.

### E5 — Every local-vs-remote branch point today

Category: **C** carry, **A** aggregation, **L** the ledger and its stores, **G** the gate and its
columns. "Uniform rule" is what the branch becomes under the operator's direction.

| # | Where | Today | Cat | Uniform rule |
|---|---|---|---|---|
| 1 | `validation_ledger.py:1126-1133` (`carry_key_verdict`) | a carry's source is `verdict()` at the base tree: local `runs/` only | C | source is any broker-accepted current verdict at the base |
| 2 | `validation_ledger.py:1341-1350` (`key_verdict`) | a carried record stands only while its local source run still reads green | C | the source is a broker record id; it stands while that record is still accepted |
| 3 | `validation_ledger.py:1232-1285` (`carry_root_candidates`; `_carry_root` `:1204-1229`; `green_trees` `:1278-1284`) | high-water roots come from local green runs only | C | roots are trees holding any broker-accepted green |
| 4 | `selective_validation.py:1801-1808` (`_parent_green` in `version_bump_carry`) | the version-bump judge carries only from a local CURRENT parent verdict | C | any broker-accepted current parent verdict |
| 5 | `selective_validation.py:1853-1867` | "carried from … via receipt" (from local only) vs `:1258-1278` "remote attestation reused" (exact tree only, never carried) | C/A | one path: reuse at the exact tree, else carry, whatever the producer |
| 6 | `selective_validation.py:1869-1880` (`high_water_carry`, `:825-923`) | high-water carry from local roots only | C | as row 3 |
| 7 | `validation_ledger.py:1288-1315` (`key_verdict`) | CURRENT means a local run; there is no remote state | L | CURRENT means a broker-accepted verdict at the tree |
| 8 | `validation_ledger.py:626-660` (`_pointer_from_runs`) | the `verdicts/` pointer is derived from `runs/` only | L | derived from broker records |
| 9 | `validation_records.py:296-312` (`begin_run` manifest) | `owner.host` only; the ADR's optional `producer: {backend: local}` (ADR `:515-521`) is never written | L | every result gets a broker record naming runtime, delivery and trust |
| 10 | `modules/work/application/attested_store.py:1-33`, `:141-147` | accepted remote results go to `attested/`, which no local reader opens | L | `attested/` stays the evidence store; the broker record is what readers read |
| 11 | `modules/work/application/validation_router.py:823-830` | an accepted remote green: "accepted at `<column>`; not recorded in the local ledger" | L | the broker writes its record; the ledger reads it |
| 12 | `modules/work/application/attested_store.py:265-269` (`_same_side`) | R2/F2: an exact-column record is read only at that column, and no other column reads one | G | removed: a broker-accepted verdict for a tree counts wherever the tree is read |
| 13 | `modules/work/application/trust_policy.py:1230-1239` (`_column_check`), `:834-840` (`reverify`) | re-verification fails a record recorded at another column; a local entry "never counts" in `reverify` | G | no column check; re-verification is the broker's at-use check for its own record |
| 14 | `modules/work/application/route_ledger.py:909-935` (`attest_checked`) | F2 at ingest: a run dispatched for one column is never attested at another | G | ingest binds the run to its requested commit and tree only |
| 15 | `selective_validation.py:1146-1187` (`_unless_head_is_m`, `_unless_head_is_r`); `bootstrap/attested_validation.py:345-401` (`reuse_filter`) | F1/R1 at read time: the gate must name its exact commit M or R, or nothing remote is read | G | exact-commit binding moves to ingest (row 14); reads key on the tree, as for local verdicts (Attested Green Decision 2) |
| 16 | `modules/config/contracts.py:1690` (`TRUST_ACCEPT_COLUMNS`) | a remote verdict can count only at `submit`, `merge`, `finish-exact`, `release-exact`; never at `molecule`, `union`, `postland`, `finish` | G | no column list; trust is per runtime and key |
| 17 | `modules/work/contracts/trust_seam.py:17-20`, `:282-283`, `:337-340`; `trust_policy.py:634-638` | `counts` is true for every `local` entry at every column with no trust entry; `Accepted` refuses a local entry | G | every runtime gets a trust decision; `local` is "always trusted" by default (see the insecure option below) |
| 18 | `modules/config/contracts.py:2442-2459` (`ValidationTrustConfig.type`) | trust entries are `gh-actions` only; `local` is refused | G | `local` gets an implicit always-trusted entry; the config section describes every runtime |
| 19 | `selective_validation.py:294-307` (`_attested_green`) | order: local current, then local carried, then (only with `release_commit`) a `release-exact` attestation; "a local current red outvotes any remote green" | A | one source: broker-accepted current, then carried; newest accepted completed verdict decides |
| 20 | `selective_validation.py:320-376` (`_ReleaseExactRead`) | the remote source exists only for the release preflight's R and step 2's B | A | removed: every reader reads every accepted verdict |
| 21 | `selective_validation.py:1833-1848` (`reuse_exact_tree`) | remote consulted only when the local state is ABSENT | A | one read |
| 22 | `modules/work/application/validation_router.py:787-795` | "a remote red never blocks — running locally"; a local red blocks (`selective_validation.py:2094-2107`) | A | a broker-accepted red blocks; a runtime whose reds the broker does not trust gets its reds recorded as advisory (a trust decision, not an aggregation rule) |
| 23 | `selective_validation.py:1190-1255` (`reverify_finish`) | a key stands on a local verdict, or (only when ABSENT) on a `finish-exact` attestation | G | stands on any broker-accepted verdict |
| 24 | `release.py:809-828` (bump-parent check) | `attested_green(parent, "release")` reads local only; RX.5 relaxes it by config when R may be remote | G | reads broker verdicts; the relaxation goes away |
| 25 | `release.py:843-851` | the legacy full-gate verdict is recorded only after a local `attested_green` | L | unchanged in substance: recorded on broker-green |
| 26 | `release.py:1109-1177` (`bump_tree_gate`) | fires B's second `release-exact` run (RX.7 option 1) | C | not fired: B carries from R by receipt |
| 27 | `release.py:1292-1306`, `:1356-1382` (`_release_push_read`, `_release_push_local` with `routed=False`) | step 2 reads B's `release-exact` attestations, then runs the rest locally, unrouted | G | one read of B's broker verdicts (current or carried); the local half runs only what has none |
| 28 | `release.py:1603-1619` (`await`) | `release_commit` only under step 2; else local only; then the legacy local verdict | G | one read |
| 29 | `prepush.py:310-335` (`_attested_green_hit`) | "every push-main profile key is current or carried": local only | G | broker verdicts |
| 30 | `selective_validation.py:1514-1578` (`release_exact_configured` / `_accepted`, `release_push_accepted`) and `contracts.py:2489-2499`, `:2629` (`release_push`) | three switches that decide whether any remote read happens at the release | G | replaced by one rollback switch (Recommendation, C5) |

Doc-level branch points in the accepted ADRs: trust ADR section 2 "`finish` is never remote"
(`:341-345`); section 6d "a remote verdict … never writes `runs/`, `verdicts/` or `carried/`"
(`:515-521`); "Storage and reads", which already designs a carry from an attested source
(written to the attested store, never to `carried/`, `:524-533`) but which was never built;
S1B F1/F2 (`:1212-1223`); RX's Option C rejection, "Remote results are never written into the
local ledger" (`:1672`, `:1743-1747`); R1/R2 (`:1788-1803`); RX.7 (`:1979-2001`).

Two branch points are **not** local-vs-remote and need no change: the receipt itself
(`release.py:289-297`), which never looks at producers, and the TTL, always-run and
catalog-drift checks (`selective_validation.py:312`), which run for every hit.

### E6 — The local runtime is already "always trusted"

The Attested Green ADR states the local store's trust model plainly: "This is a cache with
correct invalidation. It is not an authorization boundary" (`attested-green-adr.md:221`); and
`validation_ledger.py:52-56`: "anything that can write the git-private state can fake a green."
A local verdict is accepted with no identity, no signature and no verification. The operator's
"insecure always-trusted" setting for a remote runtime puts that runtime exactly where `local`
already is. The secure path for `gh-actions` (sigstore keyless, pins, validator digest, fence,
`trust_policy.py:553-615`) already works: all ten accepted records at v0.53.1's R and B (eight `release-exact`,
two `finish-exact`) carry the full list of 21 checks, `trust-config` through `runner`, with none
failed.

## Verdict — **GO**

Making carry and aggregation producer-agnostic is feasible and local: 30 branch points (E5),
each a read that today picks a store by producer and would instead read one broker record. No
branch point needs a new trust argument beyond the one the operator has made: the broker's
acceptance is the trust decision, and everything after it treats a verdict as a fact about
`(tree, cmd_hash)`, which is already how local verdicts work (Attested Green Decision 2).

For the R -> B release carry specifically:

- **Keys a version-only bump invalidates:** `docs` only (E1). The receipt marks the other ten,
  `rust` and `packages` included, unaffected, and has done so for local carries since it landed.
- **How much of B's GitHub run a carry removes:** all of it. At v0.53.1, B's run proved exactly
  the four keys R already held accepted attestations for (E2). Producer-agnostic carry removes
  the whole run: **110.6 runner-minutes, 22 jobs, one Rekor entry and one validate-ref push per
  release**, and **up to 12.3 minutes of wall clock** on the release path when `just release`
  follows `just bump` directly (`release.py:1440`). At v0.53.1 itself the wall saving would have
  been about 0, because the operator's 16-minute gap hid the run.
- **What a version-only change could break that R's proof misses:** test logic that reads the
  version or the release files' bytes (E3); it happened twice in September. Packaging, version
  parsing and lock drift are caught on the exact B by the receipt's shape check and by
  `release.yml` before PyPI (E4).
- **The residual is the same for both producers.** A local-R carry already leaves B with no run
  of the carried keys (v0.53.0). Producer-agnostic carry extends that existing, accepted state to
  remote-R releases; it does not create a new class. RX.9's step 2 residual ("no local run of an
  accepted key before publication", ADR `:2059-2063`) becomes "no run of a carried key on the
  exact published tree", which local carries already accept today.

The GO carries five conditions (C1-C5 below). C2 is the one that answers the E3 risk for both
producers, and it is cheap.

## Recommendation

### The broker record

One record per result the broker decides on, local or remote, accepted or not. Readers read
these records and nothing else; `runs/` and `attested/` become the evidence they point at.

**Where it lives.** `<git-private>/validation/broker/<tree>/<cmd_hash>/<record_id>.json`, in the
same per-hive git-private validation root as `runs/`, `verdicts/`, `carried/` and `attested/`
(`validation_records.py:192-200`; `attested_store.py:116-120`), written atomically, append-only.
The `verdicts/<tree>/<cmd_hash>.json` pointer becomes derived from broker records, as it is now
derived from `runs/` (`validation_ledger.py:626-660`), so read-repair and `bh work validation reindex`
(`work.py:2065`, `validation_ledger.py:754-812`) keep working. A cross-host or HQ-held copy is
out of scope (Attested Green Decision 6 stands).

**Writers.** The local engine, when a run completes (`validation_records.finish_run`,
`:575-627`): runtime `local`, trust `accepted` under the implicit local policy. The router, when
a remote result returns (`validation_router.py:773-840`, through `attest_checked`): runtime
`gh-actions` (later `gitea-act`, …), trust `accepted`, `accepted-unverified` (the insecure
option) or `advisory`. The route ledger's reclaim/ingest for shadows: `advisory`, always.

**Shape** (schema 1):

```json
{
  "kind": "broker-verdict",
  "schema": 1,
  "record_id": "bv-<random hex>",
  "key": "rust",
  "tree": "b7fe19cf62d7b593cbbb610015a9103102e6da67",
  "cmd_hash": "15d6aa9d4a36d44d",
  "verdict": "green",
  "exit_code": 0,
  "completed_at": "2026-12-20T05:24:53+00:00",
  "runtime": {
    "type": "gh-actions",
    "entry": "gh-actions",
    "dispatch_shape": "main-with-input",
    "runner": "github-hosted ubuntu24 X64 (the attestation's runner block)",
    "host": null
  },
  "producer": {
    "kind": "workflow",
    "repository": "beadhive/beadhive",
    "run_id": 50584719763,
    "run_attempt": 1,
    "run_url": "https://github.com/beadhive/beadhive/actions/runs/50584719763",
    "validator_digest": "<64 hex>",
    "bh_version": null
  },
  "request": {
    "commit": "2b17c379f751f0691654a78e503a8738f1c65ecc",
    "label": "release-2b17c379f751",
    "corr": "2b03725a-adbe-459a-9f3c-6cceb75a4612",
    "purpose": "gate"
  },
  "delivery": {
    "channel": "gh-artifact-fetch",
    "ingested_by_host": "6ae345b9-81a8-4c9b-8661-c5a4420fc12d",
    "ingested_at": "2026-12-20T05:25:39+00:00",
    "evidence": "attested/b7fe19cf…/15d6aa9d4a36d44d/gh-actions-50584719763-release-exact.json"
  },
  "trust": {
    "decision": "accepted",
    "policy": "signed",
    "reason": "every check holds",
    "checks": ["trust-config", "routed", "signed", "trusted-root", "verified", "run-binding",
               "request-binding", "candidate", "green", "shards", "junit", "fence", "runner"],
    "verifier": "beadhive.sigstore-keyless/v1",
    "pins_digest": "<64 hex>",
    "decided_at": "2026-12-20T05:25:39+00:00",
    "recheck_at_use": true
  }
}
```

For a local run the same record has `runtime: {type: local, entry: local, host: <host id>}`,
`producer: {kind: process, run_id: run-…, bh_version, pid}`, `delivery: {channel: in-process,
evidence: runs/<run_id>/manifest.json}`, and `trust: {decision: accepted, policy: local-implicit,
recheck_at_use: false}`. Every field maps onto data the stores already hold: the run manifest
(`validation_records.py:296-344`) and the attested record (`attested_store.py:191-231`).

- **key, tree, cmd_hash** are the identity, as today. `tree` and `cmd_hash` come from the
  client's own git and catalog (`RunRef`, `trust_seam.py:8-15`), never from the result.
- **runtime** is where it ran; **producer** is who made the claim; **request** binds a remote
  run to the commit the client dispatched it for (R1/F1 move here, to ingest).
- **delivery** is how and where the result arrived and which evidence file backs it.
- **trust** is the broker's decision and the policy that made it. Only `accepted` and
  `accepted-unverified` count. `recheck_at_use` keeps today's at-use re-verification for signed
  records (TTL, pins and digests re-read, `trust_policy.py:802-906`) as a broker check, not a
  reader rule.
- A carried record (`carried/…`, `validation_ledger.py:1137-1150`) replaces `source_run_id` with
  `source_record_id` and adds `source_runtime`, so a carry from a remote source is visible as
  such and is revoked when its source record stops being accepted.

**Aggregation, one rule for every runtime.** For one `(tree, cmd_hash)`, the newest accepted,
completed broker record decides (today's local rule, `validation_ledger.py:631-635`). An
accepted red blocks. A carry is used only when no accepted current record exists. Carries still
never chain (Attested Green Amendment 1, `attested-green-adr.md:427-432`), TTL still runs from
the source's completion, and always-run and catalog drift still run on every hit. This replaces
"a local current red outvotes any remote green" (`selective_validation.py:243-249`) with "the
newest accepted result wins" — a behaviour change to name in the ADR. The trust ADR's "green
only" rule for remote reds (`:264-268`) becomes a per-runtime trust policy: the broker records
a `gh-actions` red as `advisory` while that runtime's reds are not trusted (host-coupled keys),
and aggregation never needs to know why.

### The insecure always-trusted option

A per-runtime trust policy in the existing global-only trust section, mirroring
`hq.authority_mode`'s `signed | trusted` (`modules/config/contracts.py:3466-3474`):

```yaml
work:
  validation_trust:
    gh-actions:
      type: gh-actions
      mode: accept               # off | shadow | accept (unchanged)
      accept_keys: [rust, integration, stateful, root-composition]
      authority: signed          # signed (default) | trusted
```

- **`authority: signed`** (the default, and the only value today): every check of
  `trust_policy.py:553-615` and the verifier must hold. Nothing changes.
- **`authority: trusted`**: an opt-in waiver. The broker accepts this runtime's results without
  authenticity checks: no signature, trusted root, verifier, pins, validator-digest allow-list
  or fence proof. **Correctness checks still apply**, as "cordon and content still apply" under
  `hq.authority_mode: trusted` (`docs/CONFIGURATION.md:143`): the run binding to the client's
  route ledger entry, the client-computed tree and `cmd_hash`, `green`, complete `shards` and
  the JUnit cross-check. Records are written with `trust.decision: accepted-unverified` and
  `trust.policy: trusted`.
- **Scope.** Global (fleet) layer only, as the whole trust section already is
  (`bootstrap/attested_validation.py:6-12`); a host or per-hive value is refused. No environment
  variable may loosen it (the section already ignores `BH_WORK__VALIDATION_TRUST`); a
  `BH_VALIDATION_AUTHORITY=signed` override may only tighten, for one process. `local` takes
  no entry: it is `local-implicit`, as it is today (row 17).
- **The warning**, shaped like `hq_authority_enforce.TRUSTED_BANNER`
  (`hq_authority_enforce.py:55-58`) and emitted once per process the first time a read or a
  gate consults a trusted runtime:

  ```text
  ⚠ validation runtime gh-actions is TRUSTED — its results are accepted without signature,
    pin or fence verification (work.validation_trust.gh-actions.authority; see
    docs/CONFIGURATION.md)
  ```

  Plus: one `bh doctor` WARN per trusted runtime (as `hq_authority_enforce.doctor_warnings`,
  `:639-664`); every per-key source line that rests on such a record says `UNVERIFIED (trusted
  runtime)`; and `bh release preflight` and `just release` print the banner before anything
  one-way.
- **Rollback.** Setting `authority: signed` again makes every `accepted-unverified` record stop
  counting at its next read, because the decision is re-read against the current policy. Nothing
  needs deleting.

The R -> B win does **not** need this option: `gh-actions` already passes the signed path
(E6). It is for runtimes with no identity yet.

### Conditions for the GO

- **C1. Record first, then readers.** Land the broker record and its writers (local and
  remote) with no reader change, so every release from then on carries both stores. Flip the
  readers (E5 rows 1-8, 19-29) in one bead behind C5's switch.
- **C2. A release-exposure key the receipt always invalidates.** Add a small attest key (call it
  `release-metadata`) whose command runs exactly the tests that read release files or the
  version: the `reads_repo` tests naming a release-metadata path (E3: 36 tests in 16 files),
  `crates/beadhive/tests/native_version.rs`, and the `sync-mcp-version` /
  `sync-shim-version --check` scripts. Change `_release_metadata_receipt` to invalidate it with
  `docs` (`release.py:290`). It runs on the exact B in well under the 2 minutes B's local half
  already takes, closes E3's class before the tag leaves, and protects local-R releases too,
  which today have no such run. The implementation molecule measures its wall time on a scratch
  bump before it is made a release key.
- **C3. `docs` and the precheck keep running on B**, as now. No other change to the receipt's
  shape check.
- **C4. Carries still never chain.** `packages`, `bd-cli` and `hq-storage` ran on B at v0.53.1
  because R held only carries for them (E2). Composing receipts (root -> R paths receipt plus the
  R -> B release receipt) would save about one more minute of local wall per release, but it
  breaks Amendment 1's rule; leave it to a separate decision.
- **C5. One rollback switch.** `work.validation_broker.uniform_reads: false` (default during
  rollout) restores today's reads byte for byte: local-only carries, the column filters and the
  RX switches. Once on, the RX switches (`release_push`, the `release-exact` entries in
  `accept_at`) become inert and are retired in a follow-up.

### Smaller wins the same change unlocks (not measured as a bar)

- **R's own run shrinks.** At v0.53.1, `stateful` and `root-composition` already had
  `finish-exact` attestations at T_R (R is the finish merge), and `rust` was carried locally at
  R; R2 and `just remote-attest`'s "every release key, remote first" request still re-ran all
  four. Uniform reads would leave only `integration`: about 10 min of wall (its longest shard is
  9.1 min, plus the plan and attest jobs) and 62.1 runner-minutes instead of 12.3 and 113.9
  (the integration, plan and attest jobs of run `50582878754`). Inferred from the job table,
  not rehearsed.
- **The bump-parent relaxation (RX.5) and the separate step 2 path disappear**, because the
  parent check and the release push read the same broker verdicts as every other gate.

### ADR amendment (draft text)

To be appended to `docs/design/remote-verdict-trust-adr.md` after Amendment C12, and
referenced by a dated note on Attested Green Decision 6 and Amendment 1. It edits no accepted
text above it; where it and that text differ, this amendment governs once accepted.

> ## Amendment BT (proposed 2026-12-20) — the validation broker is the trust boundary
>
> **Bead:** `bh-c996y0` · **Molecule:** `bh-0wkdo2` · **Amends:** section 2 ("`finish` is
> never remote" and the acceptance table's column restriction), section 6 (d, "Storage and
> reads", "The trust seam"), section 8 (`accept_at`, `shadow_at` as column lists), section 11,
> Amendment S1B (F1, F2), Amendment RX (Option C, R1, R2, RX.5, RX.6, RX.7), and, by dated note,
> Attested Green Decision 6 and Amendment 1's source rule. Every other rule stands.
>
> **BT.1 Terms.** A **runtime** is where a validation job runs (`local`, `gh-actions`, and
> later others). The **broker** is the component that decides, per result, whether that result
> counts. A **broker record** is that decision, stored per `(tree, cmd_hash)` under
> `<git-private>/validation/broker/`, naming the key, the runtime, the producer, the request it
> answered, its delivery, and the trust decision with the policy that made it. A
> **broker-accepted verdict** is a broker record whose decision is `accepted` (or
> `accepted-unverified`, BT.5) under the policy in force at the read.
>
> **BT.2 The rule.** *A broker-accepted verdict carries and aggregates like any other.* Every
> reader of a verdict (exact-tree reuse at every boundary, the receipt carry, the high-water
> carry, the version-bump judge, `attested_green`, the finish re-verification, the bump-parent
> check, `bh release await`, the release push and the pre-push hook) reads broker-accepted
> verdicts by `(tree, cmd_hash)` and does not ask which runtime produced them. A carry's source
> may be any broker-accepted current verdict; the carried record names the source record and its
> runtime. There is no separate local or remote rule in carry or aggregation; the only question
> is whether the broker accepted the result.
>
> **BT.3 What it replaces.**
>
> - **R1 and F1** become ingest conditions: the broker accepts a remote result only for the
>   commit and tree its route ledger entry dispatched it for. After acceptance the verdict is a
>   fact about the tree, as a local verdict is (Attested Green Decision 2); no reader asks for
>   the exact commit.
> - **R2 and F2** are struck. No verdict is confined to a column. A verdict accepted for a tree
>   counts wherever that tree is read, and a receipt may carry it to another tree.
> - **Option C** is reversed in substance: accepted remote results are recorded where the ledger
>   reads them, as broker records. `runs/` stays the local engine's execution facts and
>   `attested/` the remote evidence; neither is read directly by a gate.
> - **Section 6d** ("a remote verdict … never writes `runs/`, `verdicts/` or `carried/`") becomes:
>   a remote result never writes `runs/`; `verdicts/` is derived from broker records; `carried/`
>   holds carries from any broker-accepted source.
> - **Section 2's "`finish` is never remote"** and the column list of `accept_at` are struck.
>   Trust is per runtime and key (`mode`, `accept_keys`, `authority`), not per column.
>   `shadow` stays a mode: a runtime in `shadow` is recorded and never accepted.
> - **RX.7** adopts option 2 with conditions: the bump tree B carries from R by the
>   release-metadata receipt whatever produced R's verdicts; no second run is dispatched for B.
>   `docs` and the `release-metadata` key (BT.6) are invalidated by the receipt and run on B.
> - **RX.5's relaxation and RX.6's `release_push` switch** are superseded: the bump-parent check
>   and the release push read broker-accepted verdicts like every other gate.
>
> **BT.4 Aggregation.** For one `(tree, cmd_hash)` the newest accepted, completed broker record
> decides; an accepted red blocks. A runtime whose reds the operator does not trust has them
> recorded as `advisory` by the broker (its trust policy), so they neither block nor count.
> Carries never chain; a carry keeps its source's age; always-run and catalog drift run on every
> hit. This replaces "a local current red outvotes any remote green".
>
> **BT.5 Always-trusted runtimes (insecure, opt-in).** `work.validation_trust.<runtime>.authority`
> is `signed` (default) or `trusted`. Under `trusted` the broker accepts the runtime's results
> without authenticity checks (signature, trusted root, pins, validator digests, fence proof),
> keeps every correctness check (run binding, client-computed tree and `cmd_hash`, green,
> complete shards, JUnit), and writes `accepted-unverified`. Global layer only; no environment
> value may loosen it. It warns once per process, in `bh doctor`, and on every source line that
> rests on it, as `hq.authority_mode: trusted` does. `local` is always trusted and takes no
> entry. Returning to `signed` stops every `accepted-unverified` record counting at its next read.
>
> **BT.6 Conditions.** (1) Broker records are written for every result before any reader reads
> them. (2) The release-metadata receipt invalidates a `release-metadata` key that runs, on the
> exact bump tree, every test that reads the version or a release file, plus the version sync
> checks; with `docs` it runs on B before the tag leaves. (3) `work.validation_broker.uniform_reads`
> is the rollback: `false` restores the pre-amendment reads byte for byte.
>
> **BT.7 Residual risk, stated plainly.** A key carried to the bump tree has no run on the exact
> published tree, whatever produced its source. That was already true for every release whose
> parent was proven locally; this amendment extends it to remote-proven parents, and BT.6 (2)
> runs the tests most likely to notice a version change. A systematic flaw in a runtime the
> broker accepts reaches publication without an independent run (RX.9, step 2); the operator
> accepts that by trusting the broker. Packaging, version parsing and lock drift remain caught
> on the exact tag by the receipt's shape check and by `release.yml` before PyPI, after the tag
> is public.
>
> **BT.8 Rollback.** Set `uniform_reads: false`. Broker records stay on disk, unread; the
> attested store, the column filters and the RX switches resume exactly as before.

### Suggested molecule shape (for `/bh:replan`, not filed here)

1. Broker record + writers (C1), no reader change; tests that every local and remote result
   yields one record and no reader changes.
2. `release-metadata` key and receipt change (C2), measured on a scratch bump.
3. Uniform readers behind `uniform_reads` (E5 rows 1-8, 19-29), with the R -> B carry from a
   remote R as the headline test.
4. The `authority: trusted` option and its warnings (BT.5).
5. Retire the RX switches and the column filters once (3) has run for a few releases.

## Open points for the operator

- Accept BT.4's aggregation change ("newest accepted result wins", replacing "local red
  outvotes remote green")? The alternative, "any accepted red at the tree blocks", is stricter
  and also producer-agnostic, but it blocks a local flake rerun that today turns green.
- C2 adds a twelfth release key. If the operator prefers not to, the alternative is accepting
  E3's residual for both producers, as today's local carries do.
