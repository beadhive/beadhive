# Spike `bh-ipwsax` — exact deletion perimeter and dependency map for bh's SQL and Git HQ client code

**Bead:** `bh-ipwsax` · **Seat:** `dev/hqm0c` · **Type:** research only (no product code)
**Umbrella:** `bh-b7xfor`, M0 `bh-i95eql` · **Date:** 2026-12-09 · **Tree:** `c8a3c162`
**Revision:** 3, after review round 2. Round 2 fixed: kept references to deleted defs,
`DaemonFailoverConfig`, `BH_HQ_OPERATOR_SETTINGS`, Q numbering, test reclassification and the
`config_store` selector sites. Round 3 fixes: `verified_anchor_role`; a slice order that
`import beadhive.cli` now survives at every step; `failover_policy` as a partial module; three
test files reclassified through string targets. The slice plan and every total were
re-derived by a step simulation (`perim3.py`, Method).
**Feeds decision on:** `bh-dt2aww` (placement home, service-host tooling, default flip, release
vehicle), and the M4 (`bh-ew6w2g`) and M5 (`bh-txg0kw`) sub-epics, which implement from this list.

## Question

What exactly does M4 delete, move or edit, and what does M5 retire, so that bh keeps hq-service
(`hq.route: api`) as its only HQ store? The answer must cover modules, functions, CLI verbs,
tests, package parts, `justfile` recipes, attest keys, config keys and docs, each with line
counts. Four outputs are required:

1. **Delete list**: every module, test, package part, recipe, attest key and config key, with
   line counts.
2. **Move list**: the shared plumbing that hive or api-route code still uses, with a proposed
   new home and its importers.
3. **API gap list**: every capability still missing on the api route, with its bh and bh-hq
   bead, or "no bead".
4. **Slice plan**: an M4/M5 bead order consistent with the filed sub-epics, or proposed
   amendments.

**Not asked:** Dolt on the HQ host, which hq-service owns. Also out of scope: hive-data SQL
(`fence_*`, `frame_merge`, `hive_forward`, `guard`, the `bh_writer`/`bh_epoch_live`
triggers) and the HQ *beads* hive, meaning the `hq-` issue store behind `bh hq init/clone`,
`intake`, `query`, `backup`/`restore` and `hq.path`/`hq.remote`. This spike does not decide
the `bh-dt2aww` questions. It shows what each answer costs. Its questions are numbered as in
`bh-dt2aww`: **Q1** director placement (G9), **Q2** Python service-host tooling (seed, restore,
migrate, receiver), **Q3** the M2 default flip and its release vehicle, **Q4** amendments to
M1-M5. Round 1 of this doc called service-host tooling "Q3"; it is Q2 throughout now.

## Method

- **Input to verify, not trust:** the analyst summary
  `/data/bees/beadhive/handoffs/speed-2026-12-09/followups/hq-sql-retirement-proposal.md`,
  the umbrella and its six sub-epics (`bh plan show`), `docs/design/hq-lifecycle-port.md`
  (gaps G1-G10), and the sibling verdict `bh-nq6z6o` (`docs/spikes/bh-nq6z6o-hq-floor-tables.md`,
  read in its worktree) for the rollback rule. The sibling census `bh-7tzr7l` had no doc yet
  when this was written.
- **Static import graph, computed by script.** The scripts are in
  `/data/bees/beadhive/scratch-builds/disp-hqm0/ipwsax/`:
  - `graph.py` parses every `.py` under `src/`, `packages/*/src`, `packages/*/tests`, `tests/`
    and `scripts/` with `ast`. It records every import, top-level and function-level, and
    resolves relative imports. Result: 2,255 nodes, 1,041 importable modules, 9,095 edges.
    Line counts are newline counts of the file.
  - `inbound.py` and `names.py` list a module's importers and the exact names each importer
    uses (`from m import a` plus `alias.attr`).
  - `sets.py` holds the perimeter as data.
  - `cut.py` lists every edge from a surviving production module into a deleted one, with
    the names and the enclosing top-level def.
  - `deadcode.py` finds the dead top-level defs of each partially deleted module. Roots are
    the names that surviving importers use. The script takes the closure over intra-module
    references, never enters seeded defs (for example `SqlControlPlane`), and iterates to a
    fixpoint across the partial modules. A `BASELINE=1` run with nothing deleted separates
    code that was already unreferenced.
  - `tests_cls.py` classifies each test file by the module its name targets, the deleted
    modules it imports and the dead E1.2 defs it uses (`deaduse.py`), plus 33 reviewed
    overrides (listed in the script). Round 1 used imports only and 34 overrides (E1.6).
  - `perim3.py` (round 3) is the step simulation behind E1.2, E1.3b, E1.6 and the slice plan.
    It gives every deleted module a slice step and every dead def the step in which its last
    user dies. Then it scans all production code and all tests. It finds these references:
    - imports, module-level and lazy;
    - `from m import dead` and `alias.dead`;
    - live defs, `__all__` and `if __name__` blocks that name a dead def of their own module;
    - aliases bound by `importlib.import_module(...)`;
    - `getattr`/`hasattr`/`monkeypatch.setattr` name strings;
    - any non-docstring string that names `beadhive.<deleted module>`. This covers
      `__import__`, `-c` preludes and `-m` targets.

    It reports three things. An **order violation** is a reference whose source dies in a later
    step than its target. An **edit site** is a surviving source; the target's step must cut
    it. The third is a walk of the module-level imports from `beadhive.cli` at each step. The
    reviewer's `dangle.py`, `dyn.py`, `tcls.py` and `clos.py` were re-run against the new
    dead set as a cross-check (`dangle3.py`, `dyn3.py`, `clos3.py`).
  - `render.py` emits the tables in this doc.
- **Dynamic references, by grep:** `importlib.import_module` and `-m beadhive.*` strings
  (`hq_why` discovers `hq_why_layer_*` by name; `daemon_factory` runs `beadhive.daemon_hq_probe`;
  `hq_control_plane` loads `hq_service_adapter` by name). Also the `BH_HQ_*` environment
  names, the central-HQ selector call sites, the `justfile`, `scripts/check_attest_catalog.py`,
  `docs/ATTEST-KEYS.md`, the config contract (`src/beadhive/modules/config/contracts.py`) and
  the docs.
- **Bead state:** `bh bd` reads in this hive, and `bd show` / `bd list` in
  `../hq-service` for the `bh-hq-*` beads. All reads only. No host, config or HQ was touched.
- **Limits.** Static analysis cannot see `getattr` with a computed name, plugin entry points
  or methods called through `plane.<method>`. Duck-typed probes such as
  `hasattr(plane, "prune_inbox")` are listed in E1.3b where found, but not counted.
  Partial-module edits are reported at top-level-def granularity, and inline branches inside a
  surviving def are listed by line, not counted. Rounds 1 and 2 classified tests by imports
  and dead-def use only. String targets (`__import__`, exec'd preludes, `monkeypatch.setattr`
  name strings) were not part of that classifier, and it missed three files (E1.6). Round 3
  includes them. Docstring-only mentions are not counted. Test classification is still static,
  plus a human review of the borderline files. It is not a run of the suite.

## Evidence

### E1. Delete list

#### E1.1 Whole modules in `src/beadhive` (32 modules, 15,759 lines)

The four groups are separate because two of them hang on `bh-dt2aww`:

- **SQL client** goes in every outcome, except the part that a Q1 or Q2 "keep" answer pins
  as a service-host island (E4).
- **Service-host tooling** goes only if Q2 says "retire from bh" (see E4). The exception is
  `hq_migrate_cli`, which cannot outlive the Git store (notes below).
- **Placement** goes only if Q1 says the director moves to an api route (see E4).
- **Git** goes in every outcome.

Round 3 moved two modules between groups. `hq_sql_runtime_schema` moved to SQL client: it is
runtime DDL that the SQL client core imports at module level, not a tool. `hq_operator_settings`
moved to placement: its placement half is what the director and `bh hq placement` use (notes).

The "surviving prod importers" column lists the edit sites that M4 must cut. Each one is
detailed in E1.3.

**SQL_DELETE** (16 modules, 9525 lines)

| Module | Lines | Surviving prod importers (edit sites) |
|---|---:|---|
| `src/beadhive/hq_sql_adapter.py` | 601 | hq_service_adapter |
| `src/beadhive/hq_sql_capabilities.py` | 269 | - |
| `src/beadhive/hq_sql_config.py` | 1651 | cli, config_store, host_runtime_gate, hq_beadyard, hq_control_plane |
| `src/beadhive/hq_sql_guard.py` | 163 | doctor, hq_authority_cli, hq_control_plane, hq_release_catalog |
| `src/beadhive/hq_sql_inbox_retention.py` | 158 | hq_authority_cli |
| `src/beadhive/hq_sql_operator.py` | 1055 | hq_control_plane, hq_release_catalog_cli |
| `src/beadhive/hq_sql_peer_liveness.py` | 111 | hq_control_plane |
| `src/beadhive/hq_sql_receiver.py` | 1252 | - |
| `src/beadhive/hq_sql_runtime.py` | 1830 | heartbeat_report, heartbeat_sender, host_release_check, hq_control_plane |
| `src/beadhive/hq_sql_session.py` | 593 | failover_policy, heartbeat_report, heartbeat_sender |
| `src/beadhive/hq_signed_hive_lease.py` | 268 | hq_control_plane |
| `src/beadhive/hq_tenure_cache.py` | 920 | config_store, frame_eligibility, heartbeat_sender, host_daemon |
| `src/beadhive/hq_tenure_refresh.py` | 121 | host_daemon |
| `src/beadhive/hq_why_layer_tenure.py` | 66 | - |
| `src/beadhive/hq_authority_fence_notice.py` | 277 | - |
| `src/beadhive/hq_sql_runtime_schema.py` | 190 | failover_policy, heartbeat_report |

**SERVICE_HOST** (4 modules, 2273 lines)

| Module | Lines | Surviving prod importers (edit sites) |
|---|---:|---|
| `src/beadhive/hq_sql_session_provision.py` | 419 | - |
| `src/beadhive/hq_seed.py` | 1239 | - |
| `src/beadhive/hq_migrate_cli.py` | 253 | cli |
| `src/beadhive/hq_transition.py` | 362 | config_store |

**PLACEMENT** (6 modules, 2559 lines)

| Module | Lines | Surviving prod importers (edit sites) |
|---|---:|---|
| `src/beadhive/hq_sql_placement.py` | 1216 | hive_forward, hq_control_plane |
| `src/beadhive/hq_placement_ops.py` | 354 | - |
| `src/beadhive/hq_placement_cli.py` | 170 | cli |
| `src/beadhive/director_failover.py` | 321 | host_daemon |
| `src/beadhive/failover_observer.py` | 299 | - |
| `src/beadhive/hq_operator_settings.py` | 199 | doctor, host_cli, hq, hq_authority_cli, hq_authority_fleet_mode, hq_release_catalog_cli, release_catalog_auto_import |

**GIT_DELETE** (6 modules, 1402 lines)

| Module | Lines | Surviving prod importers (edit sites) |
|---|---:|---|
| `src/beadhive/hq_git_broker.py` | 174 | hq_control_plane |
| `src/beadhive/hq_fleet_config.py` | 334 | hq_control_plane |
| `src/beadhive/hq_frame_lease.py` | 203 | hq_control_plane |
| `src/beadhive/hq_manifest_publication.py` | 138 | hq, hq_control_plane |
| `src/beadhive/hq_manifest_guard.py` | 82 | hq_control_plane |
| `src/beadhive/hq_beadyard_policy.py` | 471 | cli |

Notes on the classification (each one checked with `names.py`):

- `hq_sql_guard` (163 lines) is the bh-6se58 warn/refuse ladder. Its seven `guard_sql_open`
  callers are `hq_authority_cli`, `hq_control_plane`, `hq_migrate_cli`, `hq_release_catalog`,
  `hq_sql_config`, `hq_sql_operator` and `hq_sql_placement`, which confirms the analyst's
  "seven openers". The guard is needed until the last opener is gone, so it is deleted
  together with the openers, and its `doctor._data_hq_route` row goes too.
- `hq_operator_settings` (199 lines) only binds an `hq.sql` operator file. It has two halves:
  - **Non-placement half:** `select_plane` (L186-199), `configured` (L182-183),
    `operator_plane` (L168-179), `release_catalog_store` (L61-70), `load_settings`,
    `load_release_catalog_settings`, and the module-level `SqlControlPlane` import (L18). On an
    api host `select_plane()` already returns `control_plane()`, so its six non-placement
    callers collapse to `control_plane()`. They are `host_cli`, `hq`, `hq_authority_cli`,
    `hq_authority_fleet_mode`, `hq_release_catalog_cli` and `release_catalog_auto_import`; the
    last two go through `bh-2voca`/`bh-7hy5v`. The seventh, `doctor`, uses the placement
    half. This half goes in step 3, with `SqlControlPlane`.
  - **Placement half:** `placement_director` (L73-85), `load_placement_settings`,
    `_placement_binding`, `_load` and `ENV`. `director_failover.py:297-306`,
    `hq_placement_cli.py:25,117-134` and `doctor.py:1525-1529` use it. It goes with placement
    (Q1), or stays on the island if Q1 says SQL.

  Round 2 deleted the whole module in step 3. That broke `import beadhive.cli` until the
  placement bead landed, because `cli` imports `hq_placement_cli` at module level and
  `hq_placement_cli` imports `hq_operator_settings` (slice plan). **`BH_HQ_OPERATOR_SETTINGS`
  and `--operator-settings` do not retire with the module**: other surviving code reads the
  same file (E1.8). The `ENV` name and `configured()` move to `hq_authority_enforce` (E2).
- `hq_tenure_cache`, `hq_tenure_refresh` and `hq_why_layer_tenure` are SQL-only by
  construction. `hq_tenure_cache.enabled()` returns `False` on `hq.route: api`
  (`hq_tenure_cache.py:225-229`). `hq_why_layer_tenure` has no static importer: `hq_why.py:179`
  loads it by module name, so deleting the file is enough.
- `hq_authority_fence_notice` is imported only by `hq_sql_config`.
- `failover_observer` (299 lines) was not on the analyst list. Its only importers are
  `director_failover` and `hq_placement_ops`, so it falls out of the placement closure
  (found by the orphan pass).
- `failover_policy` (573 lines) is **not** a whole-module survivor, as round 2 said. It imports
  `hq_sql_runtime_schema` at module level (L40-41), and its `provision_statements` (L561-573)
  needs the Dolt `_failover.py` grant. If Q1 says api, only `self_placement.py:293`
  (`failover_after_for`) uses it after placement goes. 31 of its top-level defs (395 lines) are
  then dead, and it becomes a partial module (E1.2). If Q1 says SQL, the policy store half
  stays on the island, and the `failover_after_for` core must split away from it, so that
  `self_placement` does not import SQL DDL (E2).
- **Migration tools.** `hq_migrate_cli`, `hq_seed` and `hq_transition` are the Git-to-SQL
  config migration and its SQL-to-Git rollback. `hq_seed.py:1` says "Git-source to dedicated
  Dolt config initialization", and `hq_transition.py:1` describes the rollback export
  contract. `hq_migrate_cli` reads its Git side through `attach_fleet_config`
  (`_git_store`, L27-), whose Git branch step 2 removes. It writes through
  `SqlControlPlane(sql).config_store()` (`_sql_store`, L17-24), which step 3 removes. It
  therefore goes in step 2 whatever Q2 says. `hq_seed` and `hq_transition` read a plain Git
  checkout by subprocess. From inside the perimeter, `hq_seed` imports only `hq_sql_config`,
  `hq_transition` and `hq_sql_deadline` (moved in step 1), and `hq_transition` imports
  nothing, so a Q2 "keep" could keep them.
  If Q2 retires them, they go with `hq_migrate_cli` in step 2.
- **Not deleted, despite the analyst list:** `hq_restore` (369 lines) restores the HQ *beads*
  hive from `hq._take_backup` (tar, Dolt-native and jsonl levels), not SQL HQ. The neutral
  contracts `host_lease_contracts` (170), `hq_framelease_contracts` (135) and
  `hq_authority_payload` (13) are used by the api route and the hive fence, so they stay.
  `daemon_hq_probe` probes the HQ beads hive and stays.

#### E1.2 Modules that survive in part (9 modules, 4,943 dead lines at def level)

Dead lines are the top-level defs no longer reachable from any surviving importer once the
E1.1 modules and the seeded defs go. The "unreferenced before retirement" column lists defs
that were already unreferenced before retirement (the `BASELINE=1` run). Those are flagged, not
attributed to this work.

Round 3 changed two things. It adds `failover_policy`, computed for Q1 = api, with
`doctor._data_failover_policy`/`_data_placement_spread` treated as cut with placement. It also
seeds `hq_control_plane.verified_anchor_role` as dead with `hq.authority_anchor`.

The step column comes from `perim3.py`: a dead def dies in the step in which its last user dies
(slice plan).

| Module | Lines now | Dead defs | Dead lines | Dies in step | Unreferenced before retirement |
|---|---:|---:|---:|---|---|
| `src/beadhive/hq_control_plane.py` | 4594 | 23 | 3235 | 2 (Git defs), 3 (SQL defs) | HqControlPlane |
| `src/beadhive/hq_authority_guard.py` | 1261 | 34 | 815 | 2 (hook half and Git helpers); 3 (`legacy_binding_upgrade`, `validate_legacy_binding_transition`); 5 (`same_incumbent_after_*`, `_same_lineage`, `_LINEAGE_*`, used by `hq_sql_receiver`) | UNSIGNED_TRAILER, ZERO, config_beadyard_id, continuous, enforce, enforce_config, enforce_hive_lease, enforce_runtime, git, live_records, load_runtime, main, parentless_payload, read_config_state, read_state, signed_by, verify_operator_commit |
| `src/beadhive/failover_policy.py` | 573 | 31 | 395 | 4 (`effective`, `parse_changes`, `provision_statements`); 5 (the policy store half, with `hq_sql_placement` and the L40-41 import) | - |
| `src/beadhive/hq_release_catalog.py` | 984 | 7 | 302 | 3 | ArtifactSource, FileSource, import_release, verified_entry |
| `src/beadhive/hq_release_catalog_cli.py` | 194 | 2 | 16 | 3 (re-pointed by `bh-2voca` before it) | - |
| `src/beadhive/hq_storage_composition.py` | 183 | 7 | 91 | 5; the module itself goes then (E2) | dolt_hq_storage |
| `src/beadhive/hq_rebind_principal.py` | 452 | 4 | 41 | 3 | - |
| `src/beadhive/host_lease.py` | 779 | 1 | 19 | baseline only; the inline Git remote fallback goes in step 2 | takeover |
| `src/beadhive/hq_beadyard.py` | 814 | 1 | 29 | 2 (with `bh hq beadyard adopt`) | - |

| Module | Dead top-level defs (line ranges) |
|---|---|
| `hq_control_plane` | `_signed_expiry` L35-40; `_unavailable` L47-53; `_require_operator_key` L65-68; `_reject_reason` L75-79; `HqConsistencyToken` L109-121; `ConfigAuthoritySnapshot` L125-152; `HqControlPlane` L155-194; `session_only_lease_refusal` L204-220; `_hook_text` L272-276; `install_guard` L279-383; `_broker_url` L386-391; `bind_broker` L394-420; `candidate_ref` L423-426; `registration_ref` L429-438; `verified_anchor_role` L441-443; `GitControlPlane` L446-1646; `_validated_sql_binding` L1649-1658; `SqlControlPlane` L1681-3358; `_director_row` L3361-3365; `_managed_hive_dir` L3368-3388; `_is_checkout_root` L3391-3401; `_registry_fence_reader` L3404-3427; `host_sql_settings` L3430-3434 |
| `hq_authority_guard` | `HEAD` L18-18; `WITNESS` L19-19; `CONFIG_HEAD` L20-20; `CONFIG_DOMAIN` L22-22; `ZERO` L24-24; `POLICY` L25-25; `TRUSTED` L30-30; `UNSIGNED_TRAILER` L33-33; `git` L36-40; `refuse_release_policy` L195-199; `read_state` L386-395; `continuous` L398-403; `legacy_binding_upgrade` L406-423; `validate_legacy_binding_transition` L426-452; `same_incumbent_after_binding` L455-463; `_LINEAGE_STABLE` L469-469; `_LINEAGE_FIELDS` L470-470; `_same_lineage` L473-502; `same_incumbent_after_rotation` L505-540; `verify_operator_commit` L543-559; `signed_by` L562-566; `live_records` L569-580; `parentless_payload` L583-591; `validate_hive_policies` L594-616; `enforce_hive_lease` L638-848; `enforce_runtime` L851-961; `load_runtime` L964-977; `_beadyard_parser` L980-986; `config_beadyard_id` L998-1002; `validate_config_state` L1005-1050; `read_config_state` L1053-1061; `enforce_config` L1064-1111; `enforce` L1114-1245; `main` L1248-1257 |
| `hq_release_catalog` | `_MAX_REASON` L99-99; `ArtifactSource` L367-377; `FileSource` L381-391; `_row` L600-613; `ReleaseCatalogStore` L616-841; `verified_entry` L849-861; `import_release` L884-909 |
| `hq_release_catalog_cli` | `_store` L53-55; `_operator` L58-70 |
| `hq_storage_composition` | `is_transport_deadline` L64-68; `hq_connection_factory` L71-91; `dolt_hq_storage` L94-100; `placement_storage` L103-132; `config_history` L135-155; `runtime_statements` L158-160; `operator_capabilities` L180-183 |
| `hq_rebind_principal` | `SQL_CODE` L65-65; `sql_only_fleet_opted_in` L99-103; `state_moves` L106-118; `sql_refusal` L383-404 |
| `host_lease` | `takeover` L546-564 |
| `hq_beadyard` | `_start_sql_adoption` L654-682 |
| `failover_policy` | `FLEET_SCOPE` L74; `FLOOR_SETTING` L75; `ROLES` L77; `SETTINGS` L78; `BD_RECLAIM_S` L82; `DOLT_SERVER_SYNC_INTERVAL_S` L84; `FALSE_STALE_STRETCH_S` L86; `DEFAULT_EXECUTOR_FLOOR_S` L88; `_PREFIX` L90; `FailoverPolicyError` L93-95; `_minutes` L138-139; `Bounds` L143-178; `Refusal` L182-192; `FailoverPolicy` L196-233; `_text` L236-244; `_whole_seconds` L247-248; `load_policy` L251-355; `parse_changes` L358-394; `FailoverPolicyLost` L407-409; `FailoverPolicyUnknown` L412-414; `bounds_from` L417-429; `_default_bounds` L432-433; `_scopes` L436-445; `_rows` L448-453; `read_policy` L456-463; `_check_changes` L466-475; `policy_write` L478-516; `plan_changes` L519-521; `apply_changes` L524-552; `effective` L555-558; `provision_statements` L561-573. Live: `tenure_role`, `failover_after_for`, `ROLE_FAILOVER_AFTER_S` |

Reading the table:

- **`hq_control_plane`** drops from 4,594 to about 1,359 lines. `GitControlPlane`
  (L446-1646, 1,201 lines) and `SqlControlPlane` (L1681-3358, 1,678 lines) go, with the Git
  receive-hook installers `install_guard`/`bind_broker`. `ApiControlPlane`, `ApiConfigStore`
  and the api helpers (L3484 onward) carry no SQL or Git reference. Two kinds of surviving
  code still name the deleted classes:
  - the route factory: `control_plane()` (L3437-3448) and `attach_fleet_config()`
    (L3451-3478) must reduce to the api branch, plus a refusal;
  - `verified_anchor_role` (L441-443), a module-level function that builds a
    `GitControlPlane`. Round 2 missed it. The def-level closure kept it alive because
    `frame_eligibility.decision_for` calls it (L687-695) whenever `hq.authority_anchor` is
    set. It goes in step 2 with the anchor key, and that call site goes with it (E1.3b).

  `API_UNROUTED` (L3538-3556) shrinks per E3. `HqControlPlane` (a Protocol, L155-194) was
  already unreferenced.
- **`hq_authority_guard`** is both the Git pre-receive hook (copied into the bare HQ by
  `install_guard`, `hq_control_plane.py:320`) and the authority-record validation library that
  the api route uses: `records`, `validate_state`, `requirements`, `DOMAIN`/`DOMAIN_V2`,
  `emergency_*`, `operator_signed_expiry`, `binding`. Two kinds of code go, about 815 lines
  together:
  - the hook half (`main`, `enforce*`, `read_*`, `git`, `live_records`, and the
    `if __name__ == "__main__"` guard at L1260-1261), already unreachable from the package
    and reached only as a copied script;
  - the helpers whose only callers were Git or SQL (`validate_hive_policies`,
    `validate_config_state`, `same_incumbent_after_*`, the legacy-binding transition).

  The library stays. Its "standalone file, no package imports" constraint can be dropped once
  no hook copies it.
- **`hq_release_catalog`** loses `ReleaseCatalogStore` (L616-841, the SQL store, a guarded
  opener). The verification half (`check_attestation`, `HttpSource`, `verify_rows` and the
  rest) stays for `hq_release_artifact` and the api store `hq_release_catalog_api`.
  `import_release`, `verified_entry`, `ArtifactSource` and `FileSource` were already
  superseded by `hq_release_artifact`. Two surviving places still name the dead defs:
  - `__all__` (L53, 61, 64, 71, 77) lists all five, so `from beadhive.hq_release_catalog
    import *` would raise `AttributeError`;
  - `revoke_release` (L912) and `verify_rows` (L922) annotate `store: ReleaseCatalogStore`.
    The module has `from __future__ import annotations` (L27), so this is not a `NameError`.
    Step 3 must retype them to the api store or drop them (E1.3b).
- **`hq_storage_composition`** keeps only `dolt_hive_fence` and `hive_server_capabilities`.
  They move (E2), and then the module goes.
- **`host_lease`** is the hive-lease facade that `guard`, `localloop`, `host_adopt`,
  `host_cli`, `daemon_factory` and `self_placement` call. It is **not** deletable as a module.
  What goes is the Git **remote** fallback, which runs when no central HQ is selected (inline,
  not def-level):
  - `_frame_plane` returns `None` (L196-208, L224-231);
  - `_read` calls `gitref.read_remote` (L238-242);
  - `_cas_or_reject` calls `gitref.cas` (L276-283);
  - `_renew_if_due` reads the local cache when there is no plane (L767-771).

  The **local** `refs/bh/lease/<prefix>` ref stays. It is the hot-path cache behind
  `read_cached`/`refresh_cached` that `guard.guard_primary` reads on api hosts too
  (`host_lease.py:583-629`). `bh-wy6iye`'s title, "delete ... host_lease (refs/bh/lease)",
  needs this correction.
- **`hq_beadyard`**: SQL adoption (`_start_sql_adoption`) goes. The Git adoption journal
  goes too if `bh hq beadyard adopt` retires (E1.9). The script keeps it live, because `cli`
  still calls `adopt_legacy`. `_selected_store()` (L192-198) classifies an `ApiControlPlane`
  as `"git"`, so `bh hq beadyard` on an api host reads a Git checkout. That is a gap in E3,
  not a deletion.
- **`hq_rebind_principal`** loses its SQL-only-fleet helpers (`sql_refusal`,
  `sql_only_fleet_opted_in`, `state_moves`, `SQL_CODE`) and `BH_HQ_REBIND_SQL_ONLY_FLEET`.
  `plan_change`, `caveat` and `ORPHAN_CODE` stay for `hq_api_operator`.
- **`hq_release_catalog_cli`** loses `_operator` and `_store` (the SQL operator path).
  `release_catalog_cmd` calls them at L137, 165, 171, 179 and 183, so `bh-2voca` re-points
  those call sites.
- **`failover_policy`** (Q1 = api) keeps `failover_after_for`, `tenure_role` and
  `ROLE_FAILOVER_AFTER_S` for `self_placement`, about 180 lines with the docstring and
  imports. The policy store half goes. `effective`, `parse_changes` and
  `provision_statements` go in step 4 with their users in `hq_placement_*` and `doctor`. The
  rest goes in step 5, together with `hq_sql_placement` and the module-level
  `hq_sql_runtime_schema` import (L40-41). `__all__` (L47-71) shrinks to match.

#### E1.3 Edit sites: every edge from a surviving module into a deleted one

| Surviving module | Imports from | Names | Enclosing defs | Lines |
|---|---|---|---|---|
| `cli` | `hq_beadyard_policy` | `PolicyRefreshError`, `refresh_after_adoption` | `hq_beadyard_policy_refresh_cmd` | 1231, 1239 |
| `cli` | `hq_migrate_cli` | `migrate_cmd` | `hq_migrate_cmd` | 1143 |
| `cli` | `hq_placement_cli` | `placement_cmd` | (module level) | 116 |
| `cli` | `hq_sql_config` | `SqlConfigDocumentInvalid`, `SqlConfigError` | `_failure_detail`, `_schema_refusal_type` | 4268, 4281 |
| `config_store` | `hq_sql_config` | `SqlConfigUnavailable` | `_effective_sql_snapshot` | 328 |
| `config_store` | `hq_tenure_cache` | `enabled`, `invalidate`, `read_snapshot`, `reset` | `_effective_sql_snapshot`, `_published_new_revision`, `clear_load_cache` | 331, 337, 433, 485 |
| `config_store` | `hq_transition` | `GitMirrorPlan`, `RollbackReceipt`, `TransitionError`, `receipt_for_export`, `verify_git_export_lineage`, `verify_git_mirror`, `verify_writer_suspension` | `save_host_after_verified_export` | 789 |
| `doctor` | `hq_operator_settings` | `placement_director` | `_data_failover_policy` | 1529 |
| `doctor` | `hq_sql_guard` | `doctor_data` | `_data_hq_route` | 1711 |
| `failover_policy` | `hq_sql_runtime_schema` | `FAILOVER_POLICY_SCHEMA`, `FAILOVER_POLICY_TABLE` | (module level) | 40, 41 |
| `failover_policy` | `hq_sql_session` | `DEFAULT_SESSION_TTL_S`, `SessionError`, `_policy` | `bounds_from` | 420 |
| `frame_eligibility` | `hq_tenure_cache` | `authority_unavailable`, `cached_decision`, `offline_decision` | `_tenure_decision`, `require_eligible` | 801, 828 |
| `heartbeat_report` | `hq_sql_runtime` | `SessionOnlyIncarnation`, `SqlRuntimeError` | `generate`, `refusal_category`, `send` | 261, 428, 519, 557 |
| `heartbeat_report` | `hq_sql_runtime_schema` | `routed_to_inbox` | `generate`, `session_only_route` | 429, 540 |
| `heartbeat_report` | `hq_sql_session` | `EvidenceReport`, `NotSwitched`, `SessionRenewer`, `SessionRoute`, `evidence_table`, `publish_evidence`, `resolve_route`, `session_table` | `_direct_evidence`, `_port_renewer`, `_unswitched`, `session_evidence`, `session_renewer` | 615, 635, 677, 785, 797 |
| `heartbeat_sender` | `hq_sql_runtime` | `SessionOnlyIncarnation` | `main` | 604 |
| `heartbeat_sender` | `hq_sql_session` | `NotSwitched` | `_publish_evidence`, `_renew` | 489, 520 |
| `heartbeat_sender` | `hq_tenure_cache` | `enabled`, `mark_heartbeat` | `_heartbeat_succeeded` | 413 |
| `hive_forward` | `hq_sql_placement` | `parse_grant` | `_parse_grant` | 361 |
| `host_cli` | `hq_operator_settings` | `select_plane` | `_frame_lifecycle`, `release_upgrade_cmd` | 2161, 2359 |
| `host_daemon` | `director_failover` | `FailoverRefused`, `build_loop`, `host_hq_mode` | `_failover_loop`, `_release_catalog_loop` | 1551, 1565 |
| `host_daemon` | `hq_tenure_cache` | `enabled` | `_tenure_configured` | 1933 |
| `host_daemon` | `hq_tenure_refresh` | `TenureLoop`, `build_refresher` | `_tenure_loop` | 1947 |
| `host_release_check` | `hq_sql_runtime` | `SqlRuntimeFloorRefusal` | `_authority_verdict` | 183 |
| `host_runtime_gate` | `hq_sql_config` | `SqlConfigDocumentInvalid`, `SqlConfigError` | `is_load_failure`, `load_failure_types` | 152, 159 |
| `hq` | `hq_manifest_publication` | `HostPublicationError`, `_publish_host_manifest_git` | (module level) | 59, 60 |
| `hq` | `hq_operator_settings` | `select_plane` | `_open_admission` | 640 |
| `hq_authority_cli` | `hq_operator_settings` | `ENV`, `configured`, `select_plane` | `authority_cmd` | 266, 276, 281, 284 |
| `hq_authority_cli` | `hq_sql_guard` | `guard_sql_open` | `authority_cmd` | 370 |
| `hq_authority_cli` | `hq_sql_inbox_retention` | `resolve_retention` | `authority_cmd` | 374 |
| `hq_authority_fleet_mode` | `hq_operator_settings` | `ENV`, `select_plane` | `_join_plane`, `mode_cmd`, `profile_cmd` | 162, 344, 374, 375, 378 |
| `hq_beadyard` | `hq_sql_config` | `_digest` | `_start_sql_adoption` | 655 |
| `hq_control_plane` | `hq_fleet_config` | `GitFleetConfigRevisionStore` | `GitControlPlane` | 460 |
| `hq_control_plane` | `hq_frame_lease` | `publish`, `read` | `GitControlPlane` | 509, 567 |
| `hq_control_plane` | `hq_git_broker` | `__file__` | `_broker_url`, `install_guard` | 321, 387 |
| `hq_control_plane` | `hq_manifest_guard` | `__file__` | `install_guard` | 334 |
| `hq_control_plane` | `hq_manifest_publication` | `HostPublicationError`, `_publish_host_manifest_git` | `GitControlPlane` | 1077, 1081 |
| `hq_control_plane` | `hq_signed_hive_lease` | `SignedHiveLeaseConflict`, `resolve` | `SqlControlPlane` | 2941 |
| `hq_control_plane` | `hq_sql_config` | `SqlFleetConfigRevisionStore` | `SqlControlPlane` | 1724 |
| `hq_control_plane` | `hq_sql_guard` | `guard_sql_open` | `SqlControlPlane` | 1703 |
| `hq_control_plane` | `hq_sql_operator` | `SqlRuntimeOperator` | `SqlControlPlane` | 2025 |
| `hq_control_plane` | `hq_sql_peer_liveness` | `judge` | `SqlControlPlane` | 1811 |
| `hq_control_plane` | `hq_sql_placement` | `PlacementError`, `is_director_row`, `parse_row` | `GitControlPlane`, `SqlControlPlane`, `_director_row` | 532, 3055, 3363 |
| `hq_control_plane` | `hq_sql_runtime` | `InboxUnknown`, `SIGNED_LIVENESS_SKEW_SECONDS`, `SessionOnlyIncarnation`, `SqlRuntimeAuthority`, `SqlRuntimeDeadline`, `SqlRuntimeUnavailable`, `hive_lease_mode`, `liveness_mode`, `signed_hive_lease`, `signed_liveness` | `SqlControlPlane` | 1704, 1729, 2600, 2607, 2724, 3089, 3163, 3265 |
| `hq_release_catalog` | `hq_sql_guard` | `guard_sql_open` | `ReleaseCatalogStore` | 631 |
| `hq_release_catalog_cli` | `hq_operator_settings` | `ENV`, `load_settings`, `release_catalog_store` | `_operator`, `_store` | 54, 55, 67, 69, 70 |
| `hq_release_catalog_cli` | `hq_sql_operator` | `SqlRuntimeOperator` | `_operator` | 60 |
| `hq_service_adapter` | `hq_sql_adapter` | (module) |  |  |
| `release_catalog_auto_import` | `hq_operator_settings` | `ENV`, `release_catalog_store` | `build_loop` | 222, 226, 229 |

The largest surviving edits, besides `hq_control_plane`:

- **`heartbeat_report`**: `generate`, `send`, `session_only_route`, `_session_opener` (L594-606),
  `_direct_evidence`, `_port_renewer`, `_unswitched`, `session_evidence` and `session_renewer`
  carry the SQL sender and the SQL session renew. On api the port path is the only path.
- **`heartbeat_sender`**: the `SessionOnlyIncarnation`/`NotSwitched` handling and the
  tenure-cache mark.
- **`config_store`**:
  - `_effective_sql_snapshot` and the tenure-cache hooks;
  - `save_host_after_verified_export` (the SQL-to-Git rollback, `hq_transition`);
  - the `mode` default of `"git"` (L259).
- **`host_daemon`**:
  - `_tenure_loop` (L1947) goes;
  - `_failover_loop` (L1551) goes with placement;
  - `_release_catalog_loop` (L1565) must move to the api store first (`bh-7hy5v`). It imports
    `director_failover.host_hq_mode` (L75-81) only to pass `hq_mode=` to
    `release_catalog_auto_import.build_loop`. That helper answers `"dolt-server"` or `"git"`,
    both retired modes. An api-store loop needs no mode, so the helper gets no new home and
    dies with `director_failover`. If Q1 says SQL, it stays on the island, and the core
    `_release_catalog_loop` must not import it.
- **`cli`**:
  - `hq migrate` (L1143) and `hq placement` (L116) go;
  - `hq beadyard policy-refresh` (L1231) goes;
  - the `SqlConfigError` failure mapping goes (L4268, L4281).
- **`doctor`**: `_data_hq_route` (sql_guard) and `_data_failover_policy` (placement director).
- **`hive_forward`**: `_parse_grant` (L361) re-points to the moved `parse_grant`, and
  `hive_server_capabilities` re-points to its new home (E2).

#### E1.3b Kept references to deleted defs

E1.3 lists import edges into deleted *modules*. These are the other kind: surviving code that
names a def which E1.2 deletes from a module that stays (`SqlControlPlane`, `GitControlPlane`,
`ReleaseCatalogStore`, the Git hook installers). `deadcode.py` seeds those defs as deleted and
never enters them, so it does not report who still names them. Round 2 built the table from a
name-level scan (`from m import name` and `m.name`) and missed four kinds of reference:

- intra-module references from a live def;
- `__all__` entries;
- `importlib`-bound aliases;
- modules that are deleted *later* but still name an *earlier* step's def.

Round 3 rebuilt it from `perim3.py` (Method), which covers all four, and checked it against
the reviewer's `dangle.py`. Uses inside defs that die anyway (`SqlControlPlane` itself,
`ReleaseCatalogStore`) are left out. The "Step" column is the slice step that must make the
cut.

| Surviving site | Deleted def it names | How | Callers | If missed | Step |
|---|---|---|---|---|---|
| `local_only_rollout.py:39-55` `measured_frames` | `SqlControlPlane` (and its `_operator`, `_operator_deadline`); also reads `hq.authority_anchor` (L53) | function-level import, `isinstance` | `refusal` (L65), from `hive_local_only.py:311,332` (`repair --local-only`) and `onboard.py:977-979` (`_chk_local_only_readers`); `fleet_reader_guard.py:172-175` | ImportError at call time, not at module import | 3 (the `authority_anchor` read at L53: 2) |
| `hq_authority_expiry.py:254-275` `_frame_plane` | `SqlControlPlane`; also reads `hq.authority_anchor` and `hq.sql.runtime` (L266-268) | `importlib.import_module` plus attribute lookup (L256-262), to avoid an import cycle | `warn_if_expiring` (L295), `doctor_data` (L333) | AttributeError at run time, which no import check sees. Both callers catch `Exception` (L310 "advisory only"), so the expiry WARN line and its doctor row go silent instead of failing | 3 (the `authority_anchor` read: 2) |
| `release_catalog_auto_import.py:38-45` | `ReleaseCatalogStore` (also annotations at L71, L202) | module-level import | `host_daemon._release_catalog_loop` (lazy import, `host_daemon.py:1566`) | ImportError on first import; test collection of `test_hq_release_catalog` catches it | 3 (`bh-7hy5v` rewrites the module before that) |
| `heartbeat_report.py:582-590` `_sql_plane` | `SqlControlPlane` | function-level import, `isinstance` | `sql_plane()` (L577), from `host_release_check.py:212`; `session_renewer` (L619), `session_evidence` (L667) | ImportError at call time on a non-api host; an api host returns at L585 first | 3 |
| `heartbeat_report.py:967-974` `send_cached_beat` | `SqlControlPlane` | function-level import, `isinstance` | `heartbeat_sender.py:459-461` (`beat`) | ImportError at call time | 3 |
| `heartbeat_report.py:977-985` `register` | `SqlControlPlane` | function-level import, `isinstance` | `bh host heartbeat-report` and `bh host heartbeat-send` (`host_cli.py:93,101`) | ImportError at call time. On api both verbs already refuse ("measured heartbeat requires SQL frame authority"): delete them or route them through the port (E3 row 12) | 3 |
| `host_cli.py:2358-2366` `release_upgrade_cmd` | `SqlControlPlane` | function-level import, `isinstance` | `bh host release-upgrade` | already refuses on api (E3 row 1) | 3 |
| `hq_beadyard.py:192-198` `_selected_store` | `SqlControlPlane` | function-level import, `isinstance` | `bh hq beadyard` | E3 row 14 | 3 |
| `hq_beadyard.py:235-239` (in `inspect`), `256-258` `_protected_git_adoption_state` | `GitControlPlane` | function-level import, only when `hq.authority_anchor` is set | `bh hq beadyard`, `adopt` | goes with Git adoption (E1.9) | 2 |
| `hq_authority_cli.py:391`, `404` | `install_guard`, `bind_broker` | `hq_control_plane.<name>` attribute | `bh hq authority install`, `bind` | AttributeError; the verbs are deleted (E1.9) | 2 |
| `frame_eligibility.py:687-695` `decision_for` | `verified_anchor_role` (`hq_control_plane.py:441-443`), which builds a `GitControlPlane` | function-level import, only when `hq.authority_anchor` is set | `require_eligible` (L792, L797), `bh host` eligibility (`host_cli.py:2651`), `bh hq why` (`hq_why_layer_core.py:115`) | `ImportError` if the def goes, `NameError` if the def stays and the class goes. The `except` at L694 catches only `OSError`, `ValueError` and `AttributeError`, so either one escapes eligibility | 2 |
| `hq_control_plane.py:3443-3448`, `3466-3474` `control_plane`, `attach_fleet_config` | `GitControlPlane`; `SqlControlPlane`, `_validated_sql_binding` | intra-module | every plane selection | `NameError` on a non-api host | 2 (Git branch), 3 (SQL branch) |
| `hq_operator_settings.py:18` (module level), `61-70` `release_catalog_store`, `168-179` `operator_plane` | `SqlControlPlane`; `ReleaseCatalogStore` | module-level import; function-level import | `hq_placement_cli.py:25` (module level, and `cli.py:22,116` imports `hq_placement_cli` at module level), `director_failover.py:297`, `doctor.py:1525` | **`import beadhive.cli` fails** if `SqlControlPlane` goes while the module stays. Step 3 strips the module to its placement half (E1.1) | 3 |
| `hq_migrate_cli.py:17-24` `_sql_store` | `SqlControlPlane` | function-level import | `bh hq migrate` (`cli.py:1143`) | `ImportError` at call time. Its `_git_store` already broke in step 2, so the module goes in step 2 (E1.1) | 2 |
| `hq_release_catalog.py:53-77` `__all__`, `912` `revoke_release`, `922` `verify_rows` | `ArtifactSource`, `FileSource`, `ReleaseCatalogStore`, `import_release`, `verified_entry` | `__all__` strings; string annotations (`from __future__ import annotations`) | `hq_release_catalog_cli` (`revoke`/`verify`), `release_catalog_auto_import` | `AttributeError` on `import *`; the annotations are stale but do not fail | 3 |
| `hq_release_catalog_cli.py:137-183` `release_catalog_cmd` | `_operator`, `_store` | intra-module | `bh hq release-catalog` | `NameError` at call time | 3 (`bh-2voca` re-points) |
| `hq_authority_guard.py:1260-1261` | `main` | `if __name__ == "__main__"` | the copied hook script | `NameError` when run as a script | 2 |
| `hq_beadyard.py:788` `adopt_legacy` | `_start_sql_adoption` | intra-module | `bh hq beadyard adopt` | `NameError` | 2 (with the verb) |
| `failover_policy.py:47-71` `__all__` | the 31 dead defs | `__all__` strings | - | `AttributeError` on `import *` | 4 and 5 |
| duck-typed probes: `hq_open_admission.py:103,141` `hasattr(plane, "_operator_read")`; `hq_authority_expiry.py:154` `read_state` (`_read` without `_runtime_authority`) and the SQL branch after it; `hq_authority_cli.py:368` `hasattr(plane, "prune_inbox")` | methods that only `GitControlPlane` (`_operator_read` L839, `_read` L762) or `SqlControlPlane`/`SqlRuntimeOperator` (`prune_inbox` L2100, `hq_sql_operator.py:854`) define | `hasattr` | admission, expiry, `prune-inbox` | no failure: the branch becomes dead and always false. Remove it in the same step | 2 (Git), 3 (SQL) |
| docstrings: `hq_open_admission.py:7-8`, `hq_grant_rules.py:5`, `hq_release_artifact.py:351,509`, `hq_release_catalog_api.py:3` | `GitControlPlane`, `SqlControlPlane`, `ArtifactSource`, `import_release`, `ReleaseCatalogStore` | Sphinx cross-references | - | stale text only; fix with the code or in M5 `bh-9ft0kj` | M5 |

Two rows fail when their module is imported: `release_catalog_auto_import`, and
`hq_operator_settings` if it outlives `SqlControlPlane`. Every other code row fails only when
its path runs, so a module-import smoke test does not catch it. Each step must cut its rows in
the same commit that deletes the def:

- `bh-wy6iye` (step 2): the `GitControlPlane`, `verified_anchor_role`, hook-installer,
  `main` and `authority_anchor` rows, `frame_eligibility.decision_for` included;
- `bh-ra3hts` (step 3): the `SqlControlPlane` and `ReleaseCatalogStore` rows, including the
  `hq_operator_settings` strip.

With the slice order below, `perim3.py` finds **no order violation**, and the module-level
import walk from `beadhive.cli` reaches no deleted module or def at any of the six steps (411,
408, 381, 378, 378 and 378 reachable production modules). Round 2's order had three
violations:

- `hq_operator_settings` (then step 3) was imported by `hq_placement_cli` and
  `director_failover` (step 4);
- `hq_sql_placement` (then step 4) was imported by `hq_sql_session_provision` (step 5);
- `hq_migrate_cli` (then step 5) named `SqlControlPlane` (step 3).

The first one broke `import beadhive.cli`.

#### E1.4 The hidden Git default: where "no central HQ" falls through to Git

The Git HQ is reached by default, not only through `GitControlPlane`:

1. `HqConfig.mode` defaults to `"git"` (`contracts.py:1922`). `hq.route` defaults to
   `"sql"` (`contracts.py:2000`, `hq_port.DEFAULT_ROUTE = "sql"` at `hq_port.py:20`).
   `control_plane()` and `attach_fleet_config()` therefore return a `GitControlPlane` whenever
   `hq.sql.enabled` is false and the route is not api (`hq_control_plane.py:3443-3448`,
   `3465-3477`).
2. The central-HQ selector (`config.fleet_sql_selected()`, `host.sql_hq_selected()`,
   `config_store.sql_selected()`): the regex `fleet_sql_selected|sql_hq_selected|sql_selected\(`
   over `src/**/*.py` matches **74 lines in 19 files**. Round 1 reported 57 in 18 because it
   missed `config_store`'s own bare `sql_selected(api, ...)` calls. Six lines are the wrappers
   themselves (`config.py:358,362`, `host.py:83,85,86`, the `config_store.py:291` def) and
   three are in deleted modules (`hq_seed.py:391`, `hq_migrate_cli.py:68,119`). That leaves
   **65 decision lines in 15 surviving files**. Two of them (`config_store.py:746,812`) sit in
   `save_host_after_verified_seed`/`save_host_after_verified_export`, which die with
   `hq_migrate_cli` in step 2 (see the notes under the table), so **63 need a per-site
   decision**. Each
   one picks between the central plane and a Git-checkout path (`fleet_roster._files`, the HQ
   checkout's `fleet.yaml`, the Git lease ref):

   | File | Lines |
   |---|---|
   | `host_cli.py` | 657 676 876 1255 1274 1309 1342 1682 1738 2537 2572 |
   | `host_provision.py` | 370 446 492 568 978 1196 1321 |
   | `fleet_roster.py` | 33 47 55 68 83 114 140 |
   | `hq.py` | 180 387 571 813 918 1124 (`_registration_plane` returns `"git"` at L809-813) |
   | `gitworkspace.py` | 110 143 296 314 |
   | `guard.py` | 1266 1335 1413 |
   | `host_lease.py` | 187 607 761 |
   | `registry.py` | 813 827 916 |
   | `config_policy.py` | 91 100 |
   | `doctor.py` | 149 1808 |
   | `gitworkspace_plugin.py` | 61 |
   | `hive_local_only.py` | 238 |
   | `host_retire.py` | 509 |
   | `integrations/herdr/application_services.py` | 2865 |
   | `config_store.py` | 236 (`load_fleet_raw_for_repair`), 362 (`load_fleet`), 398 (`fleet_snapshot`), 409 (`publish_fleet_document`), 445 453 (`fleet_mutation`), 524 (`_load_uncached`), 672-674 (`save_host`), 746 (`save_host_after_verified_seed`), 812 (`save_host_after_verified_export`), 924 (`save_fleet`) |

   The `config_store` rows are the fleet-config store switch itself: SQL (and api) config
   store when selected, the Git checkout's `fleet.yaml` otherwise. They go to `bh-wy6iye`
   (drop the Git file store) and `bh-a04jul` (what "no central HQ" means once `api` is the
   default). `config.save_after_verified_hq_seed` (`config.py:440-444`) and
   `config.save_after_verified_hq_export` (`config.py:435-437`) are their only wrappers, and
   `hq_migrate_cli.py:90,195` their only callers, so all four functions die with
   `hq_migrate_cli` in step 2. `config_store.py:789` (`hq_transition` import) is cut in the
   same step. They are not in E1.2 because dead defs inside edited modules other than the nine
   partial ones were not computed (see "Unverified").

   Further `hq.mode`-defaults-to-git sites: `hq_trust_profile.py:440`
   (`hq_write_access` is true for a Git checkout), `hq_seed.py:219` and
   `hq_beadyard.py:712`. The `authority_anchor` key (Git only) is read in 12 files.
3. **These sites do not all mean "Git HQ".** On a host with no HQ service at all (a hive-only
   install, or the laptop posture where `bh hq init` runs with no remote), the same branches
   read the HQ checkout's plain `fleet.yaml` and host files. That path is unsigned and local,
   with no authority. This spike puts the plain-file read **outside** the Git HQ perimeter.
   `GitControlPlane`, the signed Git config store `hq_fleet_config`, the Git hook, the broker
   and the remote lease CAS are inside it. Whether a host with no hq-service keeps the
   plain-file posture is an open product decision with no bead (E3, row 18).

#### E1.5 Package parts

**`packages/beadhive-hq-storage-dolt`** (5,981 source lines; tests 2,111). The analyst's
"`_fence.py` and `_capabilities.py` are the hive-fence half" is incomplete. The fence half also
needs `_schema`, `_values` and `_classify`, and `_capabilities.py:46` imports
`ConnectionFactory` and `Role` from `_hq` at top level.

| File | Lines | Fate | Evidence |
|---|---:|---|---|
| `_hq.py` | 1360 | delete, after moving `Role`, `DbApiCursor`, `DbApiConnection`, `ConnectionFactory` (L111-145) to a new `_connection.py` | imported by `_capabilities` (top level), `_placement`, `_failover`, `_incarnation`, `contract` |
| `_runtime.py` | 720 | delete | HQ runtime statements; importers are only `hq_sql_*` |
| `_config.py` | 419 | delete | `DoltConfigHistory`; importer `hq_storage_composition.config_history` (dead) |
| `_incarnation.py` | 225 | delete | session/evidence SQL; importer `hq_sql_session` |
| `_placement.py` | 224 | delete with placement (Q1) | `DoltPlacementStore`, `placement_seed_statement` |
| `_failover.py` | 104 | delete with placement (Q1) | `failover_policy_grant` (used by `failover_policy`; see E2) |
| `_release_catalog.py` | 86 | delete | `CATALOG_COLUMNS` for `hq_sql_runtime` |
| `_fence.py` | 490 | keep | `DoltHiveFence`, `FenceStatementEngine`: `fence_data` and `hq_storage_composition.dolt_hive_fence` |
| `_capabilities.py` | 1071 | keep. Remove `SqlDoltAccounts.provision_hq_schema` (L851-856), `default_hq_capability` (L1054-1062) and `connection_runner` (L376-395, the HQ connection path) | `DoltHistory`/`DoltMerge`/`FenceTable` (`fence_*`), `DoltAccounts`/`Revocation` (`hive_forward`) |
| `_schema.py` | 190 | keep. Remove `committed_schema`, `_stamp_triggers`, `live_schema` (L79-131, HQ DDL) | `bump_statements`/`reclaim_statements` serve the fence |
| `_values.py`, `_classify.py` | 102, 93 | keep | shared by `_fence` and `_capabilities` |
| `__init__.py` | 233 | keep, trim exports | |
| `contract.py` | 664 | keep `DoltSqlServer` and `DoltFenceHarness`. Delete `DoltHqHarness` (L451-518) and the `_hq` import (L63) | |
| `tests/test_dolt_semantics_int.py` | 820 | split: the HQ grant/session/principal sections go, the fence-engine and write-guard sections stay | module docstring, "Layout" |
| `tests/test_hq_storage_dolt_adapter.py` | 1137 | split along the same line | |
| `tests/test_hq_storage_dolt_contract.py` | 123 | keep the fence cases. The HQ state machine goes | |
| `tests/test_hq_storage_dolt_scaffold.py` | 31 | keep, update the export list | |

Deletable: 3,138 lines in whole files, or 2,810 if placement stays. Plus about 150 lines inside
the kept files. The kept fence half is about 2,800 lines of source.

**`packages/beadhive-hq-storage`** (the port, 3,649 source lines) **stays**. Hive code imports it:
`fence_*`, `hive_forward`, `host_adopt`, `writer_adopt`, `failover_reclaim` and
`failover_policy`. Its HQ-only parts can be trimmed in `bh-ft3y0j`:

- `VersionedRecords`, `AppendLog`, `Liveness` and `CommittedHistory` in `_ports.py`;
- `InMemoryHqStorage` (`_fake.py` L306-692);
- `HqHarness`/`FakeHqHarness` and the HQ cases in `contract.py`.

`PlacementStore` and `AtomicRecords` stay while `writer_adopt` (hive writer partitioning,
`bh-oeo5u`) uses them. *Not verified at def level:* that per-port trim list is from class
ranges and importer names, not from a dead-code run like E1.2.

#### E1.6 Tests

A test file counts as using deleted code when it imports a deleted module (E1.1) **or** uses
a dead def of a partially kept module (E1.2), by `from m import name` or `alias.name`. Round 1
of this spike counted only the first. Defs that were already unreferenced before retirement
(the `BASELINE=1` run) do not count: a test that uses only those is a review item. There are
four groups, each listed in full below:

- **Delete:** 52 files, 25,407 lines. Of these, 42 have a deleted subject, and 10 are
  "DELETE-CARRY": end-to-end scenarios on a real Dolt HQ whose scenario needs an api-route
  equivalent.
- **Edit:** 73 files, 34,697 lines. They import a deleted module or use a dead def, but their
  subject survives.
- **Rename imports only:** 16 files, 6,464 lines. They import a moved module (E2) and nothing
  deleted.
- **Review only:** 25 files, 13,969 lines, that import a partially kept module (E1.2) but use
  nothing deleted. Two files that also import a moved module (`tests/harness/fake_hq_service.py`,
  `test_hq_grant_conformance`) are counted under rename-only, not here:
  `test_bd_write_fence_paths`, `test_claim_fence`, `test_config_load_cache`,
  `test_dispatch_process`, `test_docs_role_vocabulary`, `test_doctor`,
  `test_guard_primary_epoch`, `test_guard_writer_gate`, `test_guard_writer_gate_int`,
  `test_host_adopt`, `test_host_adopt_coexistence`, `test_host_daemon_runtime`,
  `test_host_lease`, `test_host_lease_cli`, `test_host_retire`, `test_host_rm_cli`,
  `test_host_runtime_stage`, `test_hq_authority_enforce`, `test_hq_bootstrap`,
  `test_hq_frame_grant_principal`, `test_hq_path_config`,
  `test_hq_release_catalog_sigstore`, `test_local_only_hives`, `test_prepush`,
  `test_release_policy_admits`. Those that exercise the `host_lease` Git remote fallback lose
  those cases in `bh-wy6iye`. Two of them use only baseline-dead defs: `test_host_lease` and
  `test_local_only_hives` call `host_lease.takeover`. If M4 also removes that superseded def,
  both become EDIT.

Round-1 reclassifications, for the record:

| File | Was | Now | Why |
|---|---|---|---|
| `test_hq_sql_deadline` (137) | rename only | DELETE | its subject is `SqlControlPlane`/`SqlRuntimeOperator` deadlines (imports `hq_sql_operator`); it has no `flock_until` case |
| `test_hq_sql_key_comments` (171) | rename only | EDIT | the fingerprint cases follow `hq_signatures`; the two grant cases (L133, L145) drive `SqlControlPlane` |
| `test_hq_operator_expiry_preserved` (182) | rename only | EDIT | `test_helper_never_shortens_and_floors_at_one_hour` tests the kept `operator_signed_expiry`; the `_drive` cases run `SqlControlPlane` mutations |
| `test_hq_sql_signatures`, `test_hq_sql_transport` | rename only (override) | EDIT | they follow the moved module, and each also drives a deleted SQL plane in a few cases (`SqlRuntimeOperator`; `SqlControlPlane`/`GitControlPlane`/`SqlRuntimeAuthority`) |
| `test_hq_api_route_plane`, `test_hq_authority_no_expiry` | rename only | EDIT | dead-def use (`GitControlPlane`/`SqlControlPlane`; `validate_config_state`) |
| `test_frame_eligibility`, `test_guard_primary`, `test_hq_authority_ceiling`, `test_hq_release_artifact`, `test_beadyard_identity`, `test_fleet_entry_triplet_core_consumers`, `test_host_heartbeat`, `test_hq_hive_policy`, `test_hq_rebind_frame_route` | review | EDIT | dead-def use, listed in the EDIT table |
| `test_hq_release_catalog` (663), `test_hq_release_catalog_sigstore`, `test_release_policy_admits` | unclassified | review | `hq_release_catalog` and `hq_release_catalog_cli` were missing from the script's partial-module set |

Round-2 reclassifications (found by the string-target scan, `perim3.py`):

| File | Was | Now | Why |
|---|---|---|---|
| `test_cli_fastpath_bd` (828) | in no group | EDIT | `_OUTAGE_PRELUDE` (L684, a child-process prelude string) imports `SqlConfigUnavailable` and `SqlFleetConfigRevisionStore` from `hq_sql_config` and patches `hq_control_plane.SqlControlPlane`. The `bh-kjxe9` outage section goes, first breaking in step 3; the fast-path cases stay |
| `test_hq_host_publication` (106) | in no group | EDIT | L88 patches `_git` on `__import__("beadhive.hq_manifest_publication")`. The Git-remote publication and NFF race cases go in step 2; `test_prior_failure_and_dry_run_never_publish` (`host_provision` gating) stays |
| `test_hq_release_catalog` (663) | review | EDIT | L537 `monkeypatch.setattr(cli, "_store", ...)` names the dead `hq_release_catalog_cli._store` (step 3, `bh-2voca`). It also drives the baseline-dead `import_release` with a `FileSource` in its `_import` helper (L155-165, 20 call sites). The rules, verbs and CLI cases otherwise stay |

`tests/test_fence_composed_int.py` names `beadhive.hq_sql_session` and
`beadhive.failover_observer` only in its module docstring (L11-12): a text fix for M5, not a
test edit.

The step in which each DELETE or EDIT file first breaks is the earliest step that deletes
something it references. A file that uses only the non-placement half of
`hq_operator_settings` breaks one step earlier than shown, in step 3 rather than 4.
`test_cli_fastpath_bd` is placed in step 3 by hand. The scan sees `hq_sql_config` (step 5) in
its prelude string, but the same string also patches `hq_control_plane.SqlControlPlane`
(step 3).

| First breaks in step | DELETE | DELETE-CARRY | EDIT |
|---|---|---|---|
| 2 (Git, migration) | 8 files, 6,726 lines | 5, 3,247 | 17, 8,064 |
| 3 (SQL planes) | 15, 8,915 | 5, 1,804 | 28, 15,774 |
| 4 (placement, Q1) | 6, 1,376 | - | 12, 4,472 |
| 5 (runtime) | 13, 3,339 | - | 16, 6,387 |

The Dolt package's `test_hq_storage_dolt_adapter.py` breaks in step 6 (E1.5). Each step's bead
must delete or edit its own row of files. Pushing every test change into `bh-3dxpp1`, as
round 2 did, leaves steps 2 to 4 red.

Dolt `_int` files deleted: **20**, 10 in DELETE and 10 in DELETE-CARRY. The analyst counted
17. `tests/test_hq_sql_*.py` has 22 files (12,544 lines), as the analyst said. Of those, 19
are deleted, and 3 are edited: `test_hq_sql_signatures` and `test_hq_sql_transport` follow
their moved modules, and `test_hq_sql_key_comments` is split.

##### Tests: DELETE: 42 files, 20356 lines

| File | Lines | Deleted modules it imports | Deleted defs it uses |
|---|---:|---|---|
| `tests/harness/hq_parity.py` | 279 | hq_sql_receiver, hq_sql_runtime | - |
| `tests/harness/sql_receiver_worker.py` | 74 | hq_sql_receiver | - |
| `tests/test_director_failover.py` | 302 | director_failover, failover_observer, hq_sql_placement | - |
| `tests/test_director_failover_int.py` | 331 | director_failover, failover_observer, hq_placement_ops, hq_sql_placement, hq_sql_runtime_schema, hq_sql_session, hq_sql_session_provision | - |
| `tests/test_emergency_sql_receiver.py` | 350 | hq_sql_receiver, hq_sql_runtime_schema | - |
| `tests/test_failover_observer.py` | 263 | failover_observer, hq_sql_placement | - |
| `tests/test_hq_authority_backend.py` | 2757 | hq_beadyard_policy, hq_fleet_config, hq_git_broker | `hq_authority_guard.CONFIG_HEAD`, `hq_authority_guard.HEAD`, `hq_authority_guard.POLICY`, `hq_authority_guard.WITNESS`, `hq_authority_guard.validate_legacy_binding_transition`, `hq_control_plane.GitControlPlane`, `hq_control_plane.bind_broker`, `hq_control_plane.candidate_ref`, `hq_control_plane.install_guard`, `hq_control_plane.registration_ref` |
| `tests/test_hq_authority_conformance.py` | 117 | hq_sql_runtime | - |
| `tests/test_hq_authority_fence_notice.py` | 257 | hq_authority_fence_notice, hq_sql_config, hq_sql_runtime | - |
| `tests/test_hq_authority_mode_isolation.py` | 95 | hq_sql_receiver | - |
| `tests/test_hq_git_broker.py` | 80 | hq_git_broker | - |
| `tests/test_hq_heartbeat_conformance.py` | 53 | hq_sql_receiver | - |
| `tests/test_hq_lease_conformance.py` | 241 | hq_sql_config, hq_sql_receiver, hq_sql_runtime | - |
| `tests/test_hq_manifest_guard.py` | 68 | hq_manifest_guard | - |
| `tests/test_hq_migrate_cli.py` | 32 | hq_migrate_cli | - |
| `tests/test_hq_rebind_frame_sql_int.py` | 403 | hq_sql_operator, hq_sql_runtime, hq_sql_runtime_schema, hq_sql_session, hq_sql_session_provision | `hq_control_plane.SqlControlPlane` |
| `tests/test_hq_rebind_sql_kept_principal_notice.py` | 49 | hq_operator_settings | - |
| `tests/test_hq_registration_conformance.py` | 53 | hq_sql_receiver | - |
| `tests/test_hq_seed.py` | 572 | hq_seed, hq_sql_config, hq_transition | - |
| `tests/test_hq_seed_roundtrip_int.py` | 407 | hq_seed, hq_sql_config, hq_transition | - |
| `tests/test_hq_signed_hive_lease.py` | 932 | hq_signed_hive_lease, hq_sql_runtime, hq_sql_session | `hq_control_plane.SqlControlPlane`, `hq_control_plane._managed_hive_dir` |
| `tests/test_hq_sql_adapter.py` | 418 | hq_sql_adapter, hq_sql_config, hq_sql_operator, hq_sql_runtime | - |
| `tests/test_hq_sql_config_degrade.py` | 254 | hq_sql_config | - |
| `tests/test_hq_sql_config_int.py` | 1269 | hq_sql_config | - |
| `tests/test_hq_sql_config_port.py` | 451 | hq_sql_config, hq_transition | - |
| `tests/test_hq_sql_deadline.py` | 137 | hq_sql_operator | `hq_control_plane.SqlControlPlane` |
| `tests/test_hq_sql_guard.py` | 167 | hq_sql_config, hq_sql_guard, hq_sql_operator, hq_sql_placement | `hq_control_plane.SqlControlPlane`, `hq_release_catalog.ReleaseCatalogStore` |
| `tests/test_hq_sql_inbox_retention.py` | 404 | hq_operator_settings, hq_sql_inbox_retention, hq_sql_operator, hq_sql_runtime | - |
| `tests/test_hq_sql_liveness_floor_int.py` | 169 | hq_sql_runtime, hq_sql_session, hq_sql_session_provision | - |
| `tests/test_hq_sql_operator_floor_refusal.py` | 221 | hq_sql_operator, hq_sql_runtime | - |
| `tests/test_hq_sql_operator_signer.py` | 149 | hq_sql_operator, hq_sql_runtime_schema | - |
| `tests/test_hq_sql_peer_liveness.py` | 310 | hq_sql_peer_liveness, hq_sql_runtime, hq_sql_runtime_schema | `hq_control_plane.SqlControlPlane` |
| `tests/test_hq_sql_placement.py` | 1081 | hq_operator_settings, hq_signed_hive_lease, hq_sql_placement | - |
| `tests/test_hq_sql_placement_int.py` | 299 | hq_sql_placement, hq_sql_runtime_schema | `hq_storage_composition.placement_storage` |
| `tests/test_hq_sql_privileges_int.py` | 128 | hq_sql_capabilities, hq_sql_runtime, hq_sql_session_provision | `hq_storage_composition.runtime_statements` |
| `tests/test_hq_sql_provision_history_int.py` | 1319 | hq_operator_settings, hq_sql_capabilities, hq_sql_config, hq_sql_placement, hq_sql_runtime, hq_sql_runtime_schema, hq_sql_session, hq_sql_session_provision | `hq_control_plane.SqlControlPlane` |
| `tests/test_hq_sql_runtime_int.py` | 2359 | hq_operator_settings, hq_sql_config, hq_sql_operator, hq_sql_runtime, hq_sql_runtime_schema | `hq_authority_guard.validate_hive_policies`, `hq_control_plane.SqlControlPlane` |
| `tests/test_hq_sql_session.py` | 988 | hq_sql_operator, hq_sql_placement, hq_sql_runtime, hq_sql_runtime_schema, hq_sql_session, hq_sql_session_provision | `hq_control_plane.SqlControlPlane` |
| `tests/test_hq_sql_session_int.py` | 815 | hq_sql_runtime, hq_sql_runtime_schema, hq_sql_session, hq_sql_session_provision | `hq_control_plane.SqlControlPlane` |
| `tests/test_hq_sql_signed_liveness.py` | 692 | hq_sql_runtime | `hq_control_plane.SqlControlPlane` |
| `tests/test_hq_tenure_cache.py` | 879 | hq_sql_config, hq_sql_session, hq_tenure_cache, hq_tenure_refresh, hq_why_layer_tenure | - |
| `tests/test_sender_stall_protocol.py` | 132 | failover_observer, hq_sql_session | - |

##### Tests: DELETE-CARRY: 10 files, 5051 lines

| File | Lines | Deleted modules it imports | Deleted defs it uses |
|---|---:|---|---|
| `tests/test_fleet_config_consumers_int.py` | 275 | hq_sql_config | `hq_control_plane.SqlControlPlane` |
| `tests/test_fleet_membership_e2e_int.py` | 1347 | hq_seed, hq_sql_config, hq_sql_operator, hq_sql_receiver, hq_sql_runtime, hq_sql_runtime_schema | `hq_control_plane.SqlControlPlane` |
| `tests/test_frame_release_rotation_int.py` | 385 | hq_seed, hq_sql_config, hq_sql_receiver | `hq_control_plane.SqlControlPlane` |
| `tests/test_frame_release_upgrade_cli_int.py` | 669 | hq_seed, hq_sql_config, hq_sql_receiver, hq_sql_runtime_schema, hq_sql_session_provision | `hq_control_plane.SqlControlPlane` |
| `tests/test_hq_authority_fleet_mode_int.py` | 233 | hq_seed, hq_sql_config, hq_sql_operator, hq_sql_receiver | `hq_control_plane.SqlControlPlane` |
| `tests/test_hq_authority_modes_acceptance_int.py` | 613 | hq_seed, hq_sql_config, hq_sql_operator, hq_sql_receiver, hq_sql_runtime_schema | `hq_control_plane.SqlControlPlane` |
| `tests/test_hq_authority_no_expiry_int.py` | 233 | hq_sql_runtime_schema | `hq_control_plane.SqlControlPlane` |
| `tests/test_hq_authority_trusted_publish_int.py` | 266 | hq_sql_operator, hq_sql_runtime_schema | `hq_control_plane.SqlControlPlane` |
| `tests/test_hq_laptop_off_acceptance_int.py` | 595 | hq_sql_config, hq_sql_runtime_schema | `hq_control_plane.SqlControlPlane` |
| `tests/test_hq_release_catalog_int.py` | 435 | hq_sql_placement, hq_sql_runtime, hq_sql_runtime_schema, hq_sql_session_provision | `hq_release_catalog.ReleaseCatalogStore` |

##### Tests: EDIT: 73 files, 34697 lines

| File | Lines | Deleted modules it imports | Deleted defs it uses |
|---|---:|---|---|
| `tests/contracts/test_hq_storage_composition.py` | 349 | failover_observer, hq_sql_config, hq_sql_placement, hq_sql_runtime_schema, hq_sql_session, hq_sql_session_provision | `hq_storage_composition.config_history`, `hq_storage_composition.dolt_hq_storage`, `hq_storage_composition.hq_connection_factory`, `hq_storage_composition.operator_capabilities`, `hq_storage_composition.placement_storage`, `hq_storage_composition.runtime_statements` |
| `tests/harness/config_tolerance.py` | 108 | hq_sql_config | - |
| `tests/harness/hq_authority_mode.py` | 91 | hq_sql_config, hq_sql_runtime | - |
| `tests/harness/hq_read_parity.py` | 289 | hq_sql_config | `hq_control_plane.SqlControlPlane` |
| `tests/stateful_fixtures.py` | 976 | hq_operator_settings, hq_tenure_cache | - |
| `tests/test_beadyard_identity.py` | 355 | - | `hq_beadyard._start_sql_adoption` |
| `tests/test_cli_fastpath_bd.py` | 828 | hq_sql_config (prelude string, L684) | `hq_control_plane.SqlControlPlane` (same string) |
| `tests/test_config_process_load_memo.py` | 340 | hq_authority_fence_notice, hq_fleet_config, hq_sql_config | - |
| `tests/test_config_validate_cli.py` | 273 | hq_sql_config | - |
| `tests/test_dolt_server_version.py` | 891 | hq_sql_config, hq_sql_operator, hq_sql_receiver, hq_sql_runtime, hq_sql_runtime_schema | `hq_release_catalog.ReleaseCatalogStore`, `hq_storage_composition.runtime_statements` |
| `tests/test_eligibility_read_memos.py` | 126 | hq_sql_config | - |
| `tests/test_failover_policy.py` | 729 | director_failover, failover_observer, hq_operator_settings, hq_sql_placement, hq_sql_runtime_schema | - |
| `tests/test_failover_reclaim_protocol.py` | 264 | hq_sql_placement | - |
| `tests/test_fake_clock.py` | 82 | hq_sql_session | - |
| `tests/test_fleet_config_consumers.py` | 938 | hq_tenure_cache | `hq_control_plane.SqlControlPlane` |
| `tests/test_fleet_entry_triplet_core_consumers.py` | 187 | - | `hq_control_plane._managed_hive_dir` |
| `tests/test_frame_eligibility.py` | 1011 | - | `hq_authority_guard.ZERO`, `hq_authority_guard.enforce_hive_lease`, `hq_control_plane.SqlControlPlane` |
| `tests/test_frame_lease_handoff.py` | 199 | hq_sql_runtime | `hq_control_plane.SqlControlPlane` |
| `tests/test_frame_release_policy.py` | 487 | hq_operator_settings | `hq_authority_guard.refuse_release_policy`, `hq_control_plane.GitControlPlane`, `hq_control_plane.SqlControlPlane` |
| `tests/test_frame_release_policy_evidence.py` | 460 | hq_sql_operator, hq_sql_runtime_schema | - |
| `tests/test_frame_release_upgrade.py` | 990 | hq_sql_operator, hq_sql_runtime_schema | `hq_authority_guard.same_incumbent_after_rotation`, `hq_control_plane.SqlControlPlane` |
| `tests/test_frame_release_upgrade_recovery.py` | 796 | hq_sql_capabilities, hq_sql_operator, hq_sql_runtime_schema, hq_sql_session, hq_sql_session_provision | - |
| `tests/test_guard_primary.py` | 896 | - | `hq_control_plane.SqlControlPlane` |
| `tests/test_heartbeat_report.py` | 782 | hq_sql_runtime, hq_sql_runtime_schema | - |
| `tests/test_hive_lease_lineage.py` | 141 | hq_sql_receiver, hq_sql_runtime_schema | `hq_authority_guard.same_incumbent_after_rotation` |
| `tests/test_host_heartbeat.py` | 718 | - | `hq_control_plane.GitControlPlane` |
| `tests/test_host_lease_renewal.py` | 316 | hq_sql_runtime | - |
| `tests/test_host_lifecycle_operator_settings.py` | 145 | hq_sql_operator | `hq_control_plane.SqlControlPlane` |
| `tests/test_host_real_home_guard.py` | 63 | hq_operator_settings | - |
| `tests/test_host_release_check.py` | 582 | hq_sql_runtime, hq_sql_runtime_schema | - |
| `tests/test_host_roles.py` | 325 | hq_manifest_guard | - |
| `tests/test_host_runtime_alerts.py` | 363 | hq_tenure_refresh | - |
| `tests/test_host_runtime_gate.py` | 872 | hq_sql_config | - |
| `tests/test_hq_admission.py` | 410 | hq_operator_settings | - |
| `tests/test_hq_api_e2e.py` | 380 | hq_sql_config, hq_sql_guard, hq_sql_operator, hq_sql_placement | `hq_control_plane.SqlControlPlane`, `hq_release_catalog.ReleaseCatalogStore` |
| `tests/test_hq_api_join.py` | 1403 | hq_sql_operator, hq_sql_session_provision | `hq_control_plane.SqlControlPlane` |
| `tests/test_hq_api_operator.py` | 935 | hq_operator_settings | `hq_control_plane.SqlControlPlane`, `hq_release_catalog.ReleaseCatalogStore`, `hq_release_catalog_cli._store` |
| `tests/test_hq_api_reads.py` | 807 | hq_sql_adapter | `hq_control_plane.SqlControlPlane` |
| `tests/test_hq_api_route_liveness.py` | 559 | hq_sql_session | `hq_control_plane.SqlControlPlane` |
| `tests/test_hq_api_route_plane.py` | 389 | - | `hq_control_plane.GitControlPlane`, `hq_control_plane.SqlControlPlane` |
| `tests/test_hq_api_trusted_fleet.py` | 193 | hq_operator_settings | - |
| `tests/test_hq_authority_ceiling.py` | 154 | - | `hq_control_plane.SqlControlPlane` |
| `tests/test_hq_authority_cli_flags.py` | 159 | hq_operator_settings | - |
| `tests/test_hq_authority_expiry.py` | 717 | hq_operator_settings | `hq_control_plane.GitControlPlane`, `hq_control_plane.SqlControlPlane` |
| `tests/test_hq_authority_fleet_mode.py` | 513 | hq_operator_settings, hq_sql_runtime | - |
| `tests/test_hq_authority_no_expiry.py` | 313 | - | `hq_authority_guard.validate_config_state` |
| `tests/test_hq_authority_status_signed.py` | 336 | hq_operator_settings, hq_sql_operator | `hq_control_plane.GitControlPlane`, `hq_control_plane.SqlControlPlane` |
| `tests/test_hq_authority_trusted.py` | 518 | hq_sql_receiver, hq_sql_runtime | `hq_authority_guard.HEAD`, `hq_authority_guard.WITNESS` |
| `tests/test_hq_authority_trusted_publish.py` | 427 | hq_operator_settings | `hq_authority_guard.POLICY`, `hq_authority_guard.TRUSTED`, `hq_authority_guard.UNSIGNED_TRAILER`, `hq_authority_guard.verify_operator_commit`, `hq_control_plane.SqlControlPlane` |
| `tests/test_hq_config_head_tolerance.py` | 292 | hq_sql_config, hq_sql_runtime | - |
| `tests/test_hq_grant_rebind.py` | 349 | hq_operator_settings | `hq_control_plane.GitControlPlane`, `hq_control_plane.SqlControlPlane` |
| `tests/test_hq_grant_rules.py` | 369 | hq_sql_adapter | - |
| `tests/test_hq_hive_policy.py` | 181 | - | `hq_authority_guard.validate_hive_policies` |
| `tests/test_hq_host_publication.py` | 106 | hq_manifest_publication (`__import__`, L88) | - |
| `tests/test_hq_lease_pending_ack.py` | 184 | hq_sql_runtime | `hq_control_plane.SqlControlPlane` |
| `tests/test_hq_operator_expiry_preserved.py` | 182 | - | `hq_control_plane.SqlControlPlane` |
| `tests/test_hq_placement_cli.py` | 544 | failover_observer, hq_operator_settings, hq_placement_ops, hq_sql_placement, hq_sql_runtime_schema | - |
| `tests/test_hq_rebind_frame_route.py` | 680 | - | `hq_rebind_principal.sql_refusal` |
| `tests/test_hq_release_artifact.py` | 941 | - | `hq_release_catalog.FileSource`, `hq_release_catalog.ReleaseCatalogStore` |
| `tests/test_hq_release_catalog.py` | 663 | - | `hq_release_catalog_cli._store` (`monkeypatch.setattr` string, L537) |
| `tests/test_hq_release_catalog_provision.py` | 181 | hq_sql_operator, hq_sql_session_provision | - |
| `tests/test_hq_session_cutover_order.py` | 377 | hq_sql_session | - |
| `tests/test_hq_session_port_routing.py` | 474 | hq_sql_session | - |
| `tests/test_hq_sql_key_comments.py` | 171 | - | `hq_control_plane.SqlControlPlane` |
| `tests/test_hq_sql_signatures.py` | 207 | hq_sql_operator | - |
| `tests/test_hq_sql_transport.py` | 536 | hq_sql_runtime | `hq_control_plane.GitControlPlane`, `hq_control_plane.SqlControlPlane` |
| `tests/test_placement_spread.py` | 176 | director_failover, hq_operator_settings, hq_sql_placement | - |
| `tests/test_plugin_settings.py` | 956 | hq_fleet_config, hq_sql_config | - |
| `tests/test_self_placement.py` | 428 | hq_operator_settings | - |
| `tests/test_trust_profiles.py` | 642 | hq_operator_settings, hq_sql_runtime | - |
| `tests/test_worktree_local_reclaim.py` | 906 | hq_sql_config | - |
| `tests/test_writer_adopt.py` | 701 | hq_sql_placement | - |
| `tests/test_writer_placement.py` | 266 | hq_operator_settings | - |

##### Tests: MOVE-ONLY: 16 files, 6464 lines

| File | Lines | Deleted modules it imports | Deleted defs it uses |
|---|---:|---|---|
| `tests/harness/fake_hq_service.py` | 1465 | - | - |
| `tests/harness/hq_session_stack.py` | 393 | - | - |
| `tests/test_backfill_judge_setup.py` | 201 | - | - |
| `tests/test_dolt_remote_credentials.py` | 298 | - | - |
| `tests/test_heartbeat_sender.py` | 577 | - | - |
| `tests/test_hq_admission_conformance.py` | 330 | - | - |
| `tests/test_hq_api_registration.py` | 166 | - | - |
| `tests/test_hq_grant_conformance.py` | 189 | - | - |
| `tests/test_hq_operator_conformance.py` | 271 | - | - |
| `tests/test_hq_service_adapter.py` | 406 | - | - |
| `tests/test_hq_service_contract.py` | 624 | - | - |
| `tests/test_hq_service_renew_contract.py` | 295 | - | - |
| `tests/test_hq_service_renew_seq.py` | 304 | - | - |
| `tests/test_hq_service_renew_wiring.py` | 208 | - | - |
| `tests/test_hq_service_verifier.py` | 495 | - | - |
| `tests/unit/bootstrap/test_beadlog_store_composition.py` | 242 | - | - |

The harness side effects:

- `tests/harness/hq_parity.py` is an opt-in pytest plugin (docs/HQ-PARITY-RUNS.md);
- `tests/harness/sql_receiver_worker.py` is a subprocess entry;
- `tests/stateful_fixtures.py` provides operator-settings and tenure fixtures to the
  stateful lane.

#### E1.7 Recipes, attest key, scripts and generated evidence

| Item | Location | Lines | Fate |
|---|---|---:|---|
| `attest-hq-storage` recipe | `justfile:240-241` | 2 | re-scope to the fence package (M5 `bh-3t76tq`) |
| `hq-storage-check` recipe | `justfile:998-1008` | 11 | re-scope: one package or two after the split |
| `hq-storage-dolt-machine` recipe | `justfile:1105-1107` | 3 | keep only if the fence state machine keeps a `dolt_machine_full` case; today it runs the HQ+fence machine (`test_hq_storage_dolt_contract.py:119`) |
| `check-all-pants` prerequisite | `justfile:166` | 1 | names `hq-storage-check` |
| root-composition comment | `justfile:901-906` | 6 | "hq-storage root dependents carry the Dolt `_int` files" stops being true |
| attest key `hq-storage` | HQ catalog `work.attest.keys` (fleet config); `scripts/check_attest_catalog.py:28,51`; `docs/ATTEST-KEYS.md:144,155-156,213,252-258`; `src/beadhive/module_inventory.py:91-92`; `src/beadhive/validation_reservations.py:90` | - | re-scope or rename. The fleet-config publication is an operator handoff |
| impact selectors | `src/beadhive/adapters/impact_paths.py:123-157` | 35 | drop `test_hq_sql_config_port`, `test_hq_sql_placement` and the deleted `_int` files |
| `pyproject.toml` | L198-199 (vendored paths), L230-231 (workspace), L248, L272-275 (`hq-storage` group), L400 (marker) | - | follow the split |
| `scripts/hq-config/` | `provision.py` 210, `schema.sql` 40, `validation.sql` 17, `README.md` 18, `listener-tls.fragment.yaml` 14, `BUILD` 11 | 310 | service-host tooling: delete or keep per Q2 |
| `scripts/check_declared_dependencies.py:62` | names `beadhive_hq_storage/contract.py` | - | follow the split |
| generated or pinned evidence | `docs/design/module-inventory-v1.json`, `docs/design/transport-projection-inventory-v1.json` (render scripts); `tests/harness/test_durations.json` (657 refs), `tests/harness/collection_index.json` (36 module refs); `docs/design/root-module-ownership.toml` (36), `docs/design/import-boundary-exceptions.toml` (34), `docs/design/capability-module-dependency-map.json` (13), `docs/design/config-consumer-migration-ledger.json`, `tests/wall_clock_allowlist.toml` (12) | - | regenerate with their generators; never hand-edit the generated ones. `just generated-evidence-check` names each one |
| wire config schema | `src/beadhive/schemas/contracts/v2.0.0/artifacts/config-v1.schema.json` and the released copies under `docs/schemas/wire/v2.*` | - | retiring a config key is a wire-contract change, so it needs a new contract release (`just wire-publish`). Released copies stay frozen |

#### E1.8 Config keys and environment names

From `src/beadhive/modules/config/contracts.py`:

| Key | Line | Fate | Bead |
|---|---|---|---|
| `hq.route` value `sql` (and `hq_port.DEFAULT_ROUTE = "sql"`, `ROUTES`) | 2000; `hq_port.py:19-20` | M2: default becomes `api`. M4: `sql` rejected with a message naming api | `bh-a04jul`, `bh-ra3hts` |
| `hq.mode` values `git`, `dolt-server`, `api` (default `git`) | 1922 | M4: `git` and `dolt-server` rejected with guidance. M5: key retired; `api` is already an alias of `route: api` | `bh-wy6iye`, `bh-oluo3f` |
| `hq.sql` (`HqSqlConfig`, 18 fields) and `HqSqlConnection` (12 fields) | 1707-1794, 1676-1704 | retire | `bh-oluo3f` |
| `HqFnoxRef` | 1658-1673 | **keep**: `backfill_cli` uses it. Rename optional | - |
| `hq.session_via_port`, `hq.session_dual_write` | 2009, 2020 | retire | `bh-oluo3f` |
| `hq.service_host`, `hq.sql_guard` | 2029, 2039 | retire after the last opener goes (M4) | `bh-oluo3f` |
| `hq.tenure_cache`, `hq.tenure_refresh` | 2092, 2081 | retire (the tenure cache is SQL-only). `hq.tenure` (2071) stays: it is a trust-profile knob | **not in `bh-oluo3f`'s title**, add |
| `hq.authority_anchor` | 1955 | retire (Git authority anchor) | **not in `bh-oluo3f`**, add |
| `hq.release_catalog.operator_settings` | 1832 | retire when auto-import moves to api | **not in `bh-oluo3f`**, add (after `bh-7hy5v`) |
| `host.daemon.failover.*` (`DaemonFailoverConfig`: `enabled`, `interval_seconds`, `max_primary_spread`, `operator_settings`), in `src/beadhive/kernel/daemon/contracts/config.py:286-330`, field at L349 | | the director failover loop, which "runs only beside a `dolt-server` HQ" and needs `hq.sql.placement_writer`. Goes with placement if Q1 says api, or stays on the service-host island if it says SQL. `max_primary_spread` also feeds `placement_spread` and the doctor spread row (`doctor.py:1543-1544`), so it moves rather than goes if placement survives on api | placement bead (E3 row 4, after `bh-is0a8b`), then **add to `bh-oluo3f`** |
| `hq.path`, `hq.remote`, `hq.api.*`, `hq.beadyard_id`, `host.lease.*` | | **keep**: the HQ beads hive, the api route, the lease cache | - |
| `hq.admission_policy`, `hq.authority_mode`, `hq.authority_expiry_recheck_s`, `hq.default_authority_mode`, `hq.trust_profile`, `hq.placement_mode` | 1956, 1968, 1977, 1987, 2051, 2062 | **keep**: trust-profile and authority-mode knobs that the api route reads (`hq_authority_enforce`, `hq_trust_profile`, `hq_authority_expiry`, `self_placement`). Their descriptions mention SQL and Git (for example `default_authority_mode`: "re-signs authority against the new config head (SQL) or signs the config commit (Git)") and need a text edit. `placement_mode: director` depends on Q1 | text only: `bh-9ft0kj` |

Environment names to retire (names only):

- `BH_HQ_TENURE_CACHE`, `BH_HQ_SQL_LIVENESS`, `BH_HQ_SQL_HIVE_LEASE`;
- `BH_HQ_SQL_GUARD`, `BH_HQ_SERVICE_HOST`, `BH_HQ_SESSION_VIA_PORT`, `BH_HQ_SESSION_DUAL_WRITE`
  (already ignored);
- `BH_HQ_REBIND_SQL_ONLY_FLEET`, `BH_HQ_INBOX_RETENTION`, `BH_HQ_BROKER_PRINCIPAL` (Git broker).

Keep `BH_HQ_ROUTE` (validated, `api` only), `BH_HQ_AUTHORITY_*`, `BH_HQ_OPERATOR_KEY` and
`BH_HQ_QUERY_*` (`hub`, the HQ beads hive).

**`BH_HQ_OPERATOR_SETTINGS` stays, narrowed.** Round 1 listed it for retirement with
`hq_operator_settings`. That contradicts E1.9, which keeps the lifecycle verbs that take it.
The file it names (or `--operator-settings`, which outranks it) has these surviving readers:

| Reader | What it reads | On api today |
|---|---|---|
| `hq_authority_enforce.py:149-169` (`operator_settings()` context, `_settings_path`, `_configured_mode` L190-217) | the file's `hq.authority_mode`, which outranks the host's own | used: `select_plane()`'s docstring says the file "still sets `hq.authority_mode`" on api |
| `hq_trust_profile.py:65-66,426-429` `holds_operator_key` | only whether the variable is set | used: it feeds `hq_write_access` (L435), `capability_policy` (L452, the frame capability ceiling) and `self_placement.py:361` (`director_credential=`) |
| `--operator-settings` on `bh host` lifecycle verbs (`host_cli.py:2271-2290`, `2331-2335`, `2410-2436`) and `bh hq authority` (`hq_authority_cli.py:54-59,146-150,221-284`) | passes the path to the two readers above and to `select_plane` | used. The parameter is in 13 published operation signatures in `kernel/operations/__init__.py`: the nine lifecycle verbs and `host release-upgrade` (L170-188), `hq authority` (L202), `hq placement` (L210) and `hq release-catalog` (L214). `hq placement` goes with placement if Q1 says api. `hq release-catalog` uses the file only for the SQL operator (`_operator`/`_store`), so it loses the parameter when `bh-2voca` re-points it. The narrowed set is **11** rows |
| `hq.release_catalog.operator_settings` (`contracts.py:1832-1836`) and `host.daemon.failover.operator_settings` | a path, with `BH_HQ_OPERATOR_SETTINGS` as fallback, for the SQL catalog writer and the director credential | SQL only; both keys retire (above) |
| messages: `hq.py:618,652`, `hq_authority_expiry.py:126`, `hq_open_admission.py:12` (`hq_control_plane.py:215` sits in a dead def) | text naming the variable | edit |

Recommended: keep the name, the flag and the operation parameter, and narrow the file to an
operator file that carries `hq.authority_mode` (and nothing under `hq.sql`). The `ENV`
constant and `configured()` move to `hq_authority_enforce`, which already reads the variable
(L169), in step 3 (E2). The `hq.sql` section requirement in `hq_operator_settings._load`
(L99-165) goes with the module's placement half. The `authority_writer` and
`release_catalog` credentials go in step 3, and `placement_writer` goes with placement. Whether
`holds_operator_key` should instead test `BH_HQ_OPERATOR_KEY`, which is what an api operator
actually signs with, is a question for `bh-ra3hts`. Renaming the flag would change the 11
narrowed operation signatures; renaming only the variable is possible but buys nothing.

#### E1.9 CLI verbs

| Verb | Fate | Why |
|---|---|---|
| `bh hq migrate` (`hq_migrate_cli`) | delete in step 2, whatever Q2 says | Git to SQL config migration and its rollback. It reads Git through `attach_fleet_config` and writes through `SqlControlPlane` (E1.1, E1.3b) |
| `bh hq placement` (`hq_placement_cli`) | delete or move to api (Q1) | SQL director CAS |
| `bh hq authority install`, `bh hq authority bind` (`hq_authority_cli.py:386-420`) | delete | Git receive hook and broker |
| `bh hq authority prune-inbox` (`hq_authority_cli.py:362-385`) | delete | SQL signed-inbox retention. Retention is hq-service's (`bh-hq-vvx`) |
| `bh hq beadyard adopt`, `bh hq beadyard policy-refresh` | delete | one-time legacy adoption on Git or SQL. `bh hq beadyard` (inspect) needs an api read (E3) |
| `bh hq release-catalog import/revoke` | re-point to the api store | today they use the SQL operator (`hq_release_catalog_cli._operator`) |
| `bh hq authority ...` and `bh host ...` lifecycle verbs with `BH_HQ_OPERATOR_SETTINGS` / `--operator-settings` | keep, plane is `control_plane()` | `select_plane()` collapses; the file still sets `hq.authority_mode` (E1.8) |
| `bh host heartbeat-report`, `bh host heartbeat-send` (`heartbeat_report.register`) | delete, or route through the port | they refuse anything but a `SqlControlPlane` today (E1.3b) |

#### E1.10 Docs (for M5 `bh-9ft0kj`)

Docs that describe the SQL or Git store. The count is the number of matches of the regex
`sql hq|hq_sql|dolt-server|git hq|refs/bh/lease|SqlControlPlane|GitControlPlane|hq\.sql|tenure cache|receiver`:

- `docs/HQ.md` (1,741 lines, 72), `docs/design/hq-lifecycle-port.md` (516, 71) and
  `docs/design/hq-storage-port-adr.md` (1,467, 55): rewrite or mark superseded.
- `docs/design/hq-placement-runbook.md` (321, 13; Q1).
- `docs/design/frame-dolt-server-hq-mode-adr.md` (284, 9).
- `docs/design/dolt-hq-config-migration-runbook.md` (195, 9).
- `docs/design/hq-service-session-cutover-runbook.md` (444, 8).
- `docs/design/hq-config-deprecation-readiness.md` (169, 6).
- `docs/design/multi-host-model-adr.md` (557, 6; the host-lease section).
- `docs/design/git-hq-authority.md` (215, 2).
- Release notes under `docs/releases/` stay as history.
- `docs/CONFIGURATION.md`, `docs/UPGRADING.md`, `docs/ATTEST-KEYS.md`,
  `docs/TEST_PROCESS_POLICY.md` (13 module references) and `docs/HQ-PARITY-RUNS.md` need
  edits.
- One docs defect: `bh-nq6z6o` E5 found the `hq_renew_seq.py:4-5` docstring is wrong. It
  survives M4, so it is a one-line fix for M5.

### E2. Move list

Each shared item, its importers **after** the E1 deletions (computed: uses inside dead defs
are excluded), and a proposed home. Module names are proposals for `bh-fufoiy`.

| Shared item | Lines | Surviving importers | Proposed home | Note |
|---|---:|---|---|---|
| `hq_sql_transport` (whole) | 401 | `hive_forward` (`FnoxBroker`, `connect`), `dolt_remote_credentials`, `beadlog_store_credentials`, `backfill_judge_setup` (`FnoxBroker`, `SqlTransportError`). Tests: 16 files | `beadhive.sql_transport` | Optional split: `FnoxBroker` is a credential broker that the XTDB beadlog store and the backfill judge use without SQL, so it could become `beadhive.fnox_secrets`. The `heartbeat_report`, `hq_control_plane`, `hq_release_catalog` and `hq_storage_composition` uses are all in dead defs |
| **`hq_sql_signatures` (whole)** | 432 | `hq_service_adapter`, `hq_service_verifier`, `hq_api_operator`, `hq_admission_signing`, `hq_frame_grant`, `hq_grant_rules`, `hq_open_admission`, `hq_rebind_principal`, `hq_authority_expiry`, `frame_release_upgrade`, `hq_control_plane` (`ApiControlPlane`, L3913 and L4056). Tests: 48 files | `beadhive.hq_signatures` | **Not on the analyst list.** It is the domain-separated payload signing (`sign_heartbeat`, `sign_authority`, `verify_authority`, `canonical`, `sql_principal`) that the api route and hq-service use. Deleting `hq_sql_*` by prefix would break the api route. Keep the wire constants (`AUTHORITY_DOMAIN`, `CATALOG_DOMAIN`) byte-identical |
| **`hq_sql_deadline.flock_until`** | 17 | `hq_service_verifier` | fold into `hq_service_verifier`, or `beadhive.flock_deadline` | **Not on the analyst list** |
| `hq_sql_placement.parse_grant` (+ `Grant`, `_unquote`, `_GRANT_LINE`) | about 35 (L991-1028) | `hive_forward._parse_grant` (L359-362) | `beadhive.dolt_grants` (one `SHOW GRANTS` parser) or inline into `hive_forward` | `check_grants`/`check_triggers`/`reads_table` are imported by `hq_sql_session_provision.py:20`, so they go in step 5 with it. A Q2 "keep" answer pins them even if Q1 says api (E4) |
| `hq_storage_composition.dolt_hive_fence` | 3 | `fence_data` | `beadhive.fence_composition` (new), beside `fence_data_port` | the rest of `hq_storage_composition` is dead (E1.2). Its last users are `hq_sql_*` modules, so the module itself goes in step 5 |
| `hq_storage_composition.hive_server_capabilities` | 10 | `hive_forward` | `beadhive.fence_composition` | uses `SqlRunner`/`DoltSqlCapabilities` from the fence half |
| fence half of `beadhive-hq-storage-dolt` | about 2,800 | `fence_data`, `fence_audit`, `fence_cutover`, `fence_orphan`, `hive_forward`, `failover_policy` (Q1) | **stays in place** for M4. Rename to `beadhive-fence-dolt` only as a later, separate step | the split is deletion only (`bh-ft3y0j`), so the wheel and workspace names hold. `ConnectionFactory`/`Role` move into `_connection.py` (E1.5) |
| `hq_authority_guard` library half | about 446 | `frame_release_policy`, `frame_release_upgrade`, `frame_emergency`, `frame_eligibility`, `hq_grant_rules`, `hq_hive_policy`, `hq_open_admission`, `heartbeat_report`, `hq_beadyard`, `hq_control_plane` | stays. Optional rename to `beadhive.hq_authority_records` | the hook half goes (E1.2) |
| `hq_sql_runtime_schema` helpers: `FAILOVER_POLICY_SCHEMA`/`FAILOVER_POLICY_TABLE` | about 12 | `failover_policy` (top-level import, L40-41) | Q1 = api: nowhere. The import and every def that uses it go in step 5 (E1.2). Q1 = SQL: with the island's policy store | `heartbeat_report.routed_to_inbox` and `failover_observer.session_table` die with the SQL sender and placement |
| `hq_sql_session.DEFAULT_SESSION_TTL_S`, `_policy`, `SessionError` | small | `failover_policy.bounds_from` (L420) | Q1 = api: nowhere, `bounds_from` is dead (step 5). Q1 = SQL: a constant in the island's policy store | lazy import, SQL session policy read |
| `failover_policy` core: `failover_after_for`, `tenure_role`, `ROLE_FAILOVER_AFTER_S` | about 35 (L100-136) | `self_placement.py:293` | Q1 = api: stays in `failover_policy`, which shrinks to it. Q1 = SQL: split it into its own module (for example `beadhive.failover_timing`), so that `self_placement` no longer imports a module with a top-level `hq_sql_runtime_schema` import | it uses only `host_roles` |
| `hq_operator_settings.ENV`, `configured()` | 3 | `hq_authority_cli` (L276-284), `hq_authority_fleet_mode`, `release_catalog_auto_import` (until `bh-7hy5v`) | `hq_authority_enforce`, which already reads `BH_HQ_OPERATOR_SETTINGS` (L169) | step 3, when the module is stripped to its placement half (E1.1) |

Not moved, because they are already neutral and stay where they are: `host_lease_contracts`,
`hq_framelease_contracts`, `hq_authority_payload`, `hq_authority_ceiling`, `hq_port`,
`hq_renew_seq`.

### E3. API gap list

"Breaks without SQL/Git" means the verb or path that fails on a host with no SQL or Git HQ
once M4 lands. Bead status is from 2026-12-09 reads.

| # | Gap | Breaks without SQL/Git | bh bead | bh-hq bead |
|---|---|---|---|---|
| 1 | G6 signed authority publish: grant, observe, lifecycle (admit/cordon/drain/park/resume/quarantine/frame-retire/emergency), release-upgrade authority step | `API_UNROUTED`: `grant`, `accept_observation`, `lifecycle`, `release_upgrade` (`hq_authority_cli`, `host_cli.py:2173,2367`) | `bh-kp6w9y` (open) | `bh-hq-418` (open) |
| 2 | G7 operator evidence read | `observe`, lifecycle verbs | `bh-kp6w9y` | `bh-hq-418` (the design doc's `bh-hq-mz3` is closed and covered rebind/release-policy only) |
| 3 | G8 fleet-config publish, fleet mode/profile, `bind_beadyard`, rebind-ambiguity repair | `bh config set --scope fleet`, `bh hq authority mode-*/profile-*`, `bind-beadyard` (`API_UNROUTED`) | `bh-ww127d` (open) | `bh-hq-7rjk`, `bh-hq-qdh` (open) |
| 4 | G9 placement: director CAS, survey, failover policy, `read_placement`, `require_frame_placeable` | `bh hq placement`, the daemon failover loop, `host_adopt` placement read, doctor failover row | `bh-is0a8b` (open, waits on the decision); `bh-oeo5u`/`bh-atr4c` | **no bead** (no placement route exists in hq-service) |
| 5 | G10 release catalog import/revoke over api | `bh hq release-catalog import/revoke` | `bh-2voca` (open), `bh-s07b1` | `bh-hq-g7k`, `bh-hq-0nd`/`bh-hq-9lz` (open) |
| 6 | daemon catalog auto-import over api | `host_daemon._release_catalog_loop`, `release_catalog_auto_import.build_loop` (SQL operator file only) | `bh-7hy5v` (open) | `bh-hq-g7k` |
| 7 | operator manifest withdraw for a dead incarnation | `bh host rm` on another host's manifest (403) | `bh-s07b1` | `bh-hq-gnix`, `bh-hq-dpq` (open) |
| 8 | host adopt with an absent lease on api | `bh host adopt` | `bh-l30zk` (open), `bh-3wui0` (blocked), `bh-jsg12` | - |
| 9 | hives-ready frame_policy on api | `bh hive ready` exclusions | `bh-w8an3p` (open) | - |
| 10 | Git-only capabilities: remote `refs/bh/lease` CAS when no central HQ; `hq authority install/bind` | lease CAS on Git-mode hosts | `bh-7fvn0g` (open) | storage spike `bh-hq-9ypj`/`bh-hq-8s63`/`bh-hq-z2ri` (git as an hq-service backend) |
| 11 | `prune_inbox` (signed inbox retention) | `bh hq authority prune-inbox` | **no bead**. Propose: retire in `bh-kp6w9y` as "meaningless on api" | `bh-hq-vvx` (retention decision) |
| 12 | `watch_state`, `heartbeat`, `heartbeat_reference`, `propose_hive_lease` | `host_heartbeat.py:77`, `host_cli.py:1131-1132`, `heartbeat_report.py:564` | `bh-kp6w9y` (acceptance: each one routed or documented as meaningless) | - |
| 13 | `fetch_config`, `load_config_authority_snapshot`, `require_hive_policy` | no surviving caller outside `hq_control_plane` (grep) | `bh-kp6w9y`: drop from `API_UNROUTED` with the planes | - |
| 14 | `bh hq beadyard` inspect on api: `_selected_store` treats `ApiControlPlane` as Git (`hq_beadyard.py:192-198`) | wrong backend on api hosts | **no bead** | - (the api snapshot already carries `beadyard_id`) |
| 15 | liveness policy setter (session/evidence TTLs) | the SQL operator path sets `hq_liveness_policy` today | **no bead** | `bh-hq-d78` (open) |
| 16 | rebind `--frame` principal on api | `bh hq authority rebind --frame` | - | `bh-hq-axs`, `bh-hq-fwl` (open) |
| 17 | release-policy plan for service-routed incarnations | `release-policy` on session-only frames | - | `bh-hq-4ze` (open) |
| 18 | a host with no hq-service (laptop or `hq init` with no remote): after `hq.mode git` retires, no protected HQ plane exists | the plain-file posture (E1.4 item 3) | **no bead**. `bh-a04jul`'s "no HQ configured: clear message" row covers only the message | - |
| 19 | fresh HQ provisioning (config DB `scripts/hq-config`, runtime DDL) | standing up a new HQ | **no bead**, decided by Q2. hq-service `migrate` owns the runtime tables (`bh-nq6z6o` E1/E2) | `bh-hq-pio.11` retires Python-provisioning acceptance |

### E4. Decision coupling: what each `bh-dt2aww` answer keeps

Computed as the import closure inside the delete set:

- **Q1, director stays service-host-local on SQL:** keeps 7,532 lines of client SQL.
  - `hq_sql_placement`, `hq_placement_ops`/`hq_placement_cli`, `director_failover`,
    `failover_observer`, and the placement half of `hq_operator_settings` (step 3 still
    strips its non-placement half);
  - and through them `hq_sql_runtime`, `hq_sql_config`, `hq_sql_session`,
    `hq_sql_capabilities`, `hq_sql_guard`, `hq_sql_runtime_schema`,
    `hq_authority_fence_notice`;
  - plus `failover_policy`'s policy store half, which must split from the core that
    `self_placement` uses (E2);
  - and the whole HQ half of `beadhive-hq-storage-dolt`.

  `bh-3dxpp1` and `bh-ft3y0j` could then not complete as filed, and `hq.sql`/`hq.sql_guard`/
  `hq.service_host` could not retire in M5.
- **Q2, service-host tooling stays in bh.** The closure that `clos.py` computes over seed,
  migrate, session provision and transition is 8,462 lines. `hq_migrate_cli` cannot survive
  step 2 (E1.1), so the realistic "keep" set (seed, transition, session provision) is 8,209
  lines. Session provision alone is 6,608. All three overlap Q1's closure, and **every one
  of them contains `hq_sql_placement`**: `hq_sql_session_provision.py:20` imports
  `check_grants`, `check_triggers` and `reads_table` from it at module level. So a Q2 "keep"
  pins at least those defs of `hq_sql_placement`, and its import closure, even if Q1 says
  api. Moving the three checkers into `hq_sql_session_provision` would cut that edge.
- **Q2, Python receiver kept:** `hq_sql_receiver` imports `hq_sql_runtime` and the schema, so
  it pulls in the same core: 6,225 lines by the same closure.
- **Rollback rule (from `bh-nq6z6o`):** "a rollback to sql is near one-way". Once a host has
  renewed through a pio.7+ hq-service, switching back to `sql` makes it `session_stale`
  within 300 s, and a service-route incarnation cannot return at all. So M2's "rollback is
  still a config change" holds only until each host's first api renew. After M3, `hq.route:
  sql` is not a usable fallback even while the code still exists. Nothing in M4 therefore
  needs to be kept for rollback. The only reason to keep SQL code is a Q1/Q2 answer that
  keeps a SQL-speaking service-host tool.

### E5. Corrections to the analyst inventory

| Analyst claim | Finding |
|---|---|
| about 24 modules, 14k lines | **Confirmed for SQL:** SQL client 16 + service-host 4 + placement 6 = 26 modules, 14,357 lines. The total perimeter with Git (6 modules, 1,402 lines) and the partial-module dead code (4,943 lines in 9 modules) is 32 whole modules and about 20.7k lines in `src/`, plus 3,138 lines in the Dolt package |
| shared plumbing: `hq_sql_transport`, `parse_grant`, `dolt_hive_fence` | **Incomplete:** `hq_sql_signatures` (11 api-route importers) and `hq_sql_deadline.flock_until` (`hq_service_verifier`) are api-route plumbing in the `hq_sql_` namespace. `hq_authority_guard` is half api library |
| `_fence.py` and `_capabilities.py` are the hive-fence half | **Incomplete:** add `_schema`, `_values`, `_classify`, the `contract.py` fence harness, and the `_hq.py` connection types (`_capabilities.py:46`) |
| receiver, runtime, session **and restore** are service-host tooling | `hq_restore` restores the HQ *beads* hive (bh-cmqp.1), so it is out of scope |
| 17 Dolt `_int` tests | 20 by import graph: 10 named SQL `_int` files, plus 10 scenario `_int` files composing a SQL HQ |
| about 22 `test_hq_sql_*` files | **Confirmed:** 22. 19 are deleted; `test_hq_sql_signatures` and `test_hq_sql_transport` follow moved modules and lose their SQL-plane cases; `test_hq_sql_key_comments` is split (E1.6) |
| Git HQ: `GitControlPlane`, `host_lease` (`refs/bh/lease`), `hq_git_broker`, `hq.mode git` | `host_lease` is the hive-lease facade on every route, and the local `refs/bh/lease` ref is the api hot-path cache. Only the Git *remote* CAS fallback goes. Git also includes `hq_fleet_config`, `hq_frame_lease`, `hq_manifest_publication`, `hq_manifest_guard`, `hq_beadyard_policy` and the hook half of `hq_authority_guard` |
| hidden default to Git when `hq.sql.enabled` is false | **Confirmed** at `hq_control_plane.py:3443-3448,3465-3477`, plus 65 selector decision lines in 15 surviving files, 63 of them needing a per-site decision (E1.4) |
| G9 "the director runs on the HQ host, so it can stay SQL" (`hq-lifecycle-port.md:402`) | It can, but then 7.5k lines of SQL client stay (E4) |

## Verdict — **GO**

The perimeter is exact and mechanical at module and top-level-def granularity:

- 32 whole modules (15,759 lines) come out of `src/beadhive`;
- so do 4,943 dead lines in 9 partially kept modules (Q1 = api);
- 3,138 lines of the Dolt package go;
- 52 test files (25,407 lines) are deleted and 73 test files are edited;
- 63 central-HQ selector lines in 15 files need a per-site decision.

Surviving modules do still depend on deleted code, in two ways, and M4 must cut both:

- the import edges into deleted modules (E1.3), and the plumbing those modules share with the
  api route, which moves first (E2);
- references to deleted *defs* inside kept modules (E1.3b). These include:
  - `frame_eligibility`, `local_only_rollout`, `hq_authority_expiry`,
    `release_catalog_auto_import`, `heartbeat_report`, `host_cli`, `hq_beadyard` and
    `hq_authority_cli`, which name `SqlControlPlane`, `GitControlPlane`,
    `verified_anchor_role`, `ReleaseCatalogStore` or the Git hook installers;
  - the `__all__` lists and live defs of `hq_release_catalog`, `hq_release_catalog_cli` and
    `failover_policy`.

  Most are lazy imports that fail only at call time. Two are worse:
  - `hq_authority_expiry._frame_plane` finds `SqlControlPlane` by `importlib` attribute
    lookup, so no import check catches it, and its callers swallow the error;
  - `frame_eligibility.decision_for`'s anchor branch would let an `ImportError` or
    `NameError` escape eligibility.

Four findings change the filed plan:

1. **The `bh-fufoiy` move list is short by two api-route modules.** `hq_sql_signatures` and
   `hq_sql_deadline` would otherwise be deleted with the `hq_sql_*` prefix and break the api
   route. A third, the `hq_authority_guard` library half, would be lost if Git is deleted by
   module.
2. **The filed M4 order is not topologically valid.** `bh-ra3hts` deletes `hq_sql_config`,
   but `hq_sql_runtime` (deleted later, in `bh-3dxpp1`) and `hq_seed` still import it. Placement
   and `hq_sql_adapter` (the SQL `HqPort` adapter) belong to no M4 bead. Round 2's own
   amended order also had three violations, one of which broke `import beadhive.cli` after
   step 3 (E1.3b). The order below is checked by a per-step simulation: it has no violation,
   and `import beadhive.cli` resolves at every step.
3. **`bh-3dxpp1`'s description is wrong in two places.** It deletes "the signature ...
   modules", but `hq_sql_signatures` is api-route plumbing that moves (E2), so it must be
   excluded. And it removes "the 17 HQ real-Dolt *int tests"; the count is 20 (E1.6).
4. **Test changes belong to the step that breaks them.** The tests split 30, 48, 18 and 29
   files across steps 2 to 5 (E1.6). They cannot all wait for `bh-3dxpp1`.

All four are fixable by amending beads. None blocks M1-M3.

## Recommendation

### Slice plan with amendments

The rule: a module or def goes in the same slice as its last importer or user, or a later
one, and every surviving reference to it is cut in that slice. `perim3.py` assigns each
deleted module and dead def a step and checks every reference in production code (E1.3b).
The steps:

| Step | Bead | Deletes (modules) | Deletes (defs) and cuts |
|---|---|---|---|
| 1 | `bh-fufoiy` | none (moves only) | moves `hq_sql_signatures`, `hq_sql_deadline.flock_until`, `hq_sql_transport`, `parse_grant`, `dolt_hive_fence`, `hive_server_capabilities` (E2) |
| 2 | `bh-wy6iye` | 6 Git modules; `hq_migrate_cli`; `hq_seed` and `hq_transition` if Q2 retires them | Git defs of `hq_control_plane` incl. `verified_anchor_role`; the hook half of `hq_authority_guard`; `_start_sql_adoption` with `adopt` |
| 3 | `bh-ra3hts` | `hq_sql_adapter`, the tenure trio, `hq_sql_operator`, `hq_sql_peer_liveness`, `hq_sql_inbox_retention`, `hq_signed_hive_lease` | `SqlControlPlane` and its helpers; `ReleaseCatalogStore`; `hq_rebind_principal` SQL helpers; the non-placement half of `hq_operator_settings` |
| 4 | placement (new, Q1 = api) | `hq_placement_ops`, `hq_placement_cli`, `director_failover`, `failover_observer`, `hq_operator_settings` | `doctor._data_failover_policy`/`_data_placement_spread`; `failover_policy.effective`/`parse_changes`/`provision_statements` |
| 5 | `bh-3dxpp1` | `hq_sql_placement` (moved here), `hq_sql_runtime`, `hq_sql_receiver`, `hq_sql_session`, `hq_sql_session_provision` (Q2), `hq_sql_capabilities`, `hq_sql_config`, `hq_sql_runtime_schema`, `hq_sql_guard`, `hq_authority_fence_notice`, `hq_storage_composition` | `failover_policy`'s policy store half; `hq_authority_guard.same_incumbent_after_*` |
| 6 | `bh-ft3y0j` | Dolt package HQ half (E1.5) | `__init__` exports, `contract.py:63`, `_capabilities.py:46` |

**M4 (`bh-ew6w2g`), amended:**

1. **`bh-fufoiy` move.** Add `hq_sql_signatures` to `hq_signatures`, and
   `hq_sql_deadline.flock_until`, to its scope. Name the new homes from E2. `hive_forward`'s
   `parse_grant` import (L361) is re-pointed here, so step 5 is free to delete
   `hq_sql_placement`. The `_connection.py` extraction inside the Dolt package may go here or
   in step 6. Its acceptance row "no hive module imports an `hq_sql_*` module" should become
   "no surviving module imports an `hq_sql_*` module", because the api route is the larger
   importer.
2. **`bh-wy6iye` Git**, before step 3. It deletes no module that a later step imports. It
   uses `hq_sql_placement.PlacementError`/`is_director_row` only inside `GitControlPlane`,
   which goes with it. Round 2 ran it in parallel with step 3. That works only if
   `_signed_expiry` and `_require_operator_key`, which both planes use, go with whichever
   bead lands second. Amend the title or description:
   - `host_lease` keeps the facade and the local ref cache, and only the remote Git CAS
     fallback goes (E1.2);
   - add `hq_fleet_config`, `hq_frame_lease`, `hq_manifest_publication`, `hq_manifest_guard`,
     `hq_beadyard_policy`, the hook half of `hq_authority_guard` (with its L1260-1261 main
     guard), `hq authority install/bind`, `bh hq beadyard adopt/policy-refresh`, and
     `hq.authority_anchor`;
   - add `bh hq migrate` (`hq_migrate_cli`, `cli.py:1143`), whose Git side this step removes.
     The functions that only it calls go with it: `config_store.save_host_after_verified_seed`/
     `_export` (L746, L789, L812) and `config.save_after_verified_hq_seed`/`_export` (E1.4).
     If Q2 retires seeding, also add `hq_seed` and `hq_transition`;
   - the 63 selector sites (E1.4, including the 11 `config_store` store-switch lines) each get
     a decision. Recommended: when no central HQ is selected, keep the plain-file `fleet.yaml`
     read and refuse any authority write naming `hq.route api`. This waits on the E3 row 18
     decision, and the `config_store` lines also on `bh-a04jul`'s "no HQ configured" row;
   - cut the E1.3b step-2 rows in the same commit:
     - `frame_eligibility.decision_for` (L687-695), with `verified_anchor_role`;
     - `hq_beadyard` (L235-239, L256-258, L788);
     - `hq_authority_cli` (L391, L404);
     - `hq` (L59-60) and `hq_control_plane` (L16, module level);
     - the `control_plane`/`attach_fleet_config` Git branches;
     - the `_operator_read`/`_read` probes in `hq_open_admission` and `hq_authority_expiry`;
     - the `hq.authority_anchor` reads in `local_only_rollout` (L53) and
       `hq_authority_expiry` (L266).
   - delete or edit the 30 test files that first break here (E1.6).
3. **`bh-ra3hts` SQL planes:**
   - delete `SqlControlPlane` and its helpers, `hq_sql_adapter` (and `hq_service_adapter`'s
     `sql` route at L1323), the tenure trio, `hq_sql_operator`, `hq_sql_peer_liveness`,
     `hq_sql_inbox_retention`, `hq_signed_hive_lease`, the SQL `ReleaseCatalogStore` (with
     the `__all__` entries and the `revoke_release`/`verify_rows` annotations) and the
     `hq_rebind_principal` SQL helpers;
   - **strip `hq_operator_settings` to its placement half; do not delete it here.** Drop the
     module-level `SqlControlPlane` import (L18), `operator_plane`, `select_plane`,
     `configured`, `release_catalog_store`, `load_settings` and
     `load_release_catalog_settings`. Collapse its six non-placement importers to
     `control_plane()` (E1.1; `doctor`'s use is placement and goes in step 4), and move
     `ENV`/`configured()` to `hq_authority_enforce` (E2). Deleting the whole module here, as
     round 2 proposed, breaks `import beadhive.cli` until step 4: `cli` imports
     `hq_placement_cli` at module level, which imports it;
   - **move `hq_sql_config` out of this bead and into `bh-3dxpp1`.** Only
     `SqlFleetConfigRevisionStore` disappears from the planes here; the module stays until
     runtime goes.
   - cut every E1.3b step-3 row in the same commit:
     - `local_only_rollout.measured_frames`;
     - `hq_authority_expiry._frame_plane`. Add a test that the expiry WARN still fires on
       api, because its callers swallow errors;
     - `release_catalog_auto_import`;
     - the three `heartbeat_report` sites and the `bh host heartbeat-report`/`heartbeat-send`
       verbs;
     - `host_cli.release_upgrade_cmd`;
     - `hq_beadyard._selected_store`;
     - the `control_plane`/`attach_fleet_config` SQL branches;
     - the `prune_inbox` probe;
   - its title says "the operator-settings SQL binding": keep `BH_HQ_OPERATOR_SETTINGS`,
     `--operator-settings` and the operation parameter, narrowed to `hq.authority_mode` (E1.8);
   - this bead needs `bh-7hy5v`/`bh-2voca` (catalog on api) and `bh-kp6w9y` merged first.
     `bh-2voca` re-points `hq_release_catalog_cli.release_catalog_cmd` (L137-183);
   - delete or edit the 48 test files that first break here (E1.6).
4. **New bead or a `bh-dt2aww` outcome: placement.** If Q1 says api, a bead after `bh-is0a8b`
   and after step 3 deletes:
   - `hq_placement_ops`, `hq_placement_cli` (`cli.py:22,116`), `director_failover` (with
     `host_hq_mode`, E1.3), `failover_observer`, and what is left of `hq_operator_settings`;
   - `doctor._data_failover_policy`/`_data_placement_spread`, and the daemon's
     `_failover_loop` (`host_daemon.py:1551`);
   - `failover_policy.effective`, `parse_changes` and `provision_statements`;
   - `host.daemon.failover` (`DaemonFailoverConfig`). Keep `max_primary_spread` if api
     placement still spreads primaries.

   **`hq_sql_placement` is not in this step.** `hq_sql_session_provision.py:20` imports it at
   module level, so it goes in step 5 with its last importer. After this step its only
   remaining importers are `hq_sql_session_provision` and dead code. The bead also deletes or
   edits the 18 test files that first break here. If Q1 says "stays SQL", skip this step and
   re-scope step 5, `bh-ft3y0j` and M5 `bh-oluo3f` to leave the E4 closure behind as a
   service-host island. Recommended form for that island: its own optional package, so
   `bh`'s core import graph is free of it. `failover_policy` must split first (E2).
5. **`bh-3dxpp1` runtime:**
   - delete `hq_sql_placement` (moved here from round 2's step 4), `hq_sql_runtime`,
     `hq_sql_receiver`, `hq_sql_session`, `hq_sql_capabilities`, `hq_sql_config` (moved here
     from step 3), `hq_sql_runtime_schema`, `hq_sql_guard`, `hq_authority_fence_notice` and
     `hq_storage_composition`;
   - per Q2, also `hq_sql_session_provision` and `scripts/hq-config`;
   - cut `failover_policy`'s policy store half and its module-level `hq_sql_runtime_schema`
     import (L40-41);
   - cut the SQL sender and session paths in `heartbeat_report`/`heartbeat_sender`,
     `doctor._data_hq_route`, `host_runtime_gate`, `host_release_check`, `cli` (L4268,
     L4281), `config_store` (L328) and `hq_authority_cli` (L370);
   - delete or edit the 29 test files that first break here;
   - amend the description: exclude `hq_sql_signatures` from "the signature ... modules" (it
     moves in step 1), and change "17 HQ real-Dolt *int tests" to 20.
6. **`bh-ft3y0j` split**, after steps 2 to 5: E1.5 file list.

The 10 DELETE-CARRY files first break in step 2 (5 files) and step 3 (5 files), not in
`bh-3dxpp1`. Before its step lands, each one needs an api-route equivalent named, or an
explicit "covered by hq-service e2e" note.

**M5 (`bh-txg0kw`), amended:**

- **`bh-3t76tq`:** unchanged, but it depends on `bh-ft3y0j`. Today all three M5 beads are
  roots. Add the dependency on the M4 epic, or keep relying on the epic-level
  `bh-txg0kw` → `bh-ew6w2g` edge, which already exists.
- **`bh-oluo3f`:** add `hq.tenure_cache`, `hq.tenure_refresh`, `hq.authority_anchor`,
  `hq.release_catalog.operator_settings` and `host.daemon.failover.*` (if placement goes),
  plus the env names in E1.8. `BH_HQ_OPERATOR_SETTINGS` is **not** on that list: it is
  narrowed, not retired. Note that a key retirement is a wire contract release (E1.7). Its
  fleet handoff goes to the operator.
- **`bh-9ft0kj`:** use the E1.10 list. Add these text fixes:
  - the `hq_renew_seq.py:4-5` docstring;
  - the docstring cross-references in E1.3b;
  - the test-docstring mentions (`test_fence_composed_int.py:11-12`, E1.6);
  - the SQL/Git wording in the kept `HqConfig` key descriptions (E1.8).

**M2 (`bh-a04jul`):** record the `bh-nq6z6o` rollback rule in its description. "Rollback is
still a config change" is true only before a host's first api renew.

### Beads to add to the `bh-wol1ka` groom list

These are open (one is deferred) and become obsolete, in addition to the proposal's list:

- `bh-l4s72`/`bh-sdpyw` (hosted Git HQ authority spike);
- `bh-v854a` (SQL release-catalog account);
- `bh-oueud` (raw-SQL move behind the port; status **deferred**, not open);
- `bh-uhd31` (SQL phase-3 ops);
- `bh-ilr1h.4` (director credential, if Q1 says api).

### Unverified or not done here

- **Dead-code depth:** method-level dead code inside surviving classes, and plugin dispatch,
  were not analysed (static def level only). Def-level dead code was computed only for the
  nine partial modules of E1.2. `failover_policy`'s figure assumes Q1 = api. Defs in other
  edited modules that die with the perimeter were found by hand where noticed, not by a run.
  Two of those, `doctor._data_failover_policy` and `_data_placement_spread`, were fed to the
  run as cuts. The others are `config.save_after_verified_hq_seed` and
  `save_after_verified_hq_export`, and `config_store.save_host_after_verified_seed` and
  `save_host_after_verified_export`, all dying with `hq_migrate_cli`. Expect more in
  `heartbeat_report`, `heartbeat_sender`, `host_daemon`, `doctor` and `config_store`. Those
  extra deaths can only make a partial module's dead set larger. They cannot create an order
  violation, because every such site is an edit site cut in its target's step.
- **Kept references and step order (E1.3b, slice plan):** `perim3.py` follows imports, names,
  `__all__`, `importlib`-bound aliases, and literal `getattr`/`hasattr`/`setattr` names. It
  does not follow a name computed at run time, or an alias passed through a function argument.
  Its `beadhive.cli` walk follows module-level imports only. A lazy import fails at call time,
  which is what the edit-site lists are for. It assumes each edit site is cut in its target's
  step, as the slice plan says. Steps 1 to 6 were simulated with `hq_migrate_cli`, `hq_seed`
  and `hq_transition` in step 2 (Q2 = retire). If Q2 keeps `hq_seed` and `hq_transition`,
  they stay on the island. They name nothing deleted before step 5, so the order still holds.
- **`beadhive-hq-storage` port trim:** the per-port trim list (E1.5) was not computed with a
  dead-code run.
- **Test edits:** the EDIT test files were classified by imports, dead-def use and string
  targets (round 3), not by running them. Docstring-only mentions were excluded. The
  first-break step of a file comes from its module- and def-level references. A file that uses
  only the step-3 half of `hq_operator_settings` is listed one step late. Each step's bead
  should record before/after collection counts.
- **Host census:** whether any live host is on `hq.mode git` or a Python receiver is unknown.
  That is `bh-7tzr7l`'s census, and its doc did not exist at writing time.
- **Placement gap (row 4):** no hq-service placement route bead exists. That was confirmed by
  reading the hq-service bead list, not by asking its planner.
