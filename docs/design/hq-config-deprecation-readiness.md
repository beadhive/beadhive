# HQ configuration cutover and deprecation readiness

Assessment scope: config-only cutover readiness for `bh-zg0lp`. This document records the merged
implementation and isolated proof, identifies what an authorized deployer must still verify, and
keeps eventual repository retirement as a separate decision. It does not report a production
cutover.

## Current assessment

- **Implementation:** public seed, guarded selector, latest-authority Git export, config-only
  bootstrap, and the composed local lifecycle have passed managed review and isolated tests in the
  nested integration tree. This worktree starts from nested commit
  `8cb0c5a595314a1937a6faf9ab93720415c40524` (tree `f8c7f02cb8cc51499e56b469eea23cf2b2b75775`); it
  is not a final-main or public-release pin. The final E2E change is source commit `2d347746` and
  is represented by the merged [fleet membership E2E evidence](fleet-membership-e2e-evidence.md).
- **`CONFIG_CUTOVER_READY`: PENDING live deployment.** No central endpoint, production HOST
  selector, source-HQ identity, writer freeze, deployment grant, or deployed fresh-host readback
  was changed or verified by these fixtures. Do not mark the old configuration historical or claim
  automatic publication has stopped yet.
- **`BEADS_READY`, `AUTHORITY_READY`, and `ADMITTED/ELIGIBLE`: separate statuses.** Local SQL
  configuration attachment does not prove the Beads store is usable, runtime authority is current,
  or a frame is admitted and eligible. Production observations remain pending.
- **`REPOSITORY_RETIREMENT_NOT_READY`.** HQ-origin data, signer/custody, credentials, replication
  and restore paths have not all been independently restored and verified. Config cutover alone
  does not authorize archive, deletion, or credential revocation.

The accepted E2E managed review covers an isolated TLS Dolt fixture and signed synthetic runtime.
It does not contact a production endpoint, modify an existing Beads installation or HOST selector,
enroll an actual actor, or execute a real worker issue. The managed gate reports nine stock groups
green; the stateful run reports 9,337 passed / 12 skipped, and the integration run reports 76
passed / 4 skipped. Source and evidence are in [the E2E design
record](fleet-membership-e2e-evidence.md), including its explicit test boundaries.

## Config consumers, writers and enrollment paths

The [config consumer migration ledger](config-consumer-migration-ledger.json) is the migration
ratchet for retiring the legacy `beadhive.config` and `beadhive.config_schema` facades in favour of
the config module's consumer port (`CapabilitySettings`, reached from production code through
`beadhive.config_consumer_ports`). `scripts/config_dependency_ledger.py` measures the checkout
statically (AST): which production and test files import either facade, and every test patch point
that monkeypatches the facade directly, by string target, or through a declared adapter alias. The
ledger commits the extraction baseline, the removal prerequisites, and CEILINGS only: the files
allowed to import a facade and, per test file, the most patch points it may hold. Its `--check`
(run by `just generated-evidence-check` and by
`tests/unit/modules/config/test_dependency_ledger.py`) fails when a file exceeds its ceiling; fewer
is always allowed, and it prints the live counts against the ceilings. No line numbers or live
counts are committed (bh-j926ql), so an unrelated change that shifts lines or adds a config key
regenerates nothing; a ceiling moves only by a deliberate commit (the default run tightens, `--admit`
raises). Ceilings are keyed by file path, so renaming or moving a test file that holds patch points,
or a production file that still imports a legacy facade, reads as a new file over its ceiling: that
change needs `--admit` (the old path's ceiling is dropped by the next tightening run). The ledger describes code dependencies; it does not prove that any live host currently
selected Dolt. Most consumers reach config through the shared facade, not by connecting directly to
HQ.

| Surface | Source path and behavior | Accepted isolated proof | Live cutover evidence still required |
|---|---|---|---|
| Config reads and backend selection | [`config_store.py`](../../src/beadhive/config_store.py): `_validated_selection`, `sql_selected`, `_load_uncached`, `_load_sql`, `load_fleet`, and `load`; [`hq_control_plane.py`](../../src/beadhive/hq_control_plane.py): `attach_fleet_config`. HOST `hq.sql.enabled` selects the committed SQL snapshot; the committed fleet document must declare `hq.mode: dolt-server`. Invalid/unavailable SQL fails closed; there is no silent Git fallback. Git remains an explicit supported mode for other fleets. | [`test_normal_consumers_use_committed_revision_cas_and_never_fall_back`](../../tests/test_fleet_config_consumers_int.py); [`test_committed_sql_config_publication_and_floor`](../../tests/test_hq_sql_config_int.py). | Record the deployed selector, backend identity/generation, TLS server identity, trusted revision and committed readback. Confirm consumers on each deployed host use the selected central snapshot. |
| Config writes and initial switch | [`config_store.py`](../../src/beadhive/config_store.py): `publish_fleet_document`, `fleet_mutation`, `save_fleet`, `save_host`, `save_host_after_verified_seed`; [`hq_seed.py`](../../src/beadhive/hq_seed.py): `plan`, `prepare`, `apply`, `reconcile`. Seed checks the actual source and destination against the reviewed plan and switches HOST only after exact committed readback. | [`test_seed_rechecks_actual_file_set_status_and_content_before_dml`](../../tests/test_hq_seed.py); [`test_public_initial_seed_and_original_receipt_survive_later_publication`](../../tests/test_hq_sql_config_int.py); [public seed round trip](../../tests/test_hq_seed_roundtrip_int.py). | Re-plan from current HQ/config bytes and current HOST ownership; record exact source HEAD/status, ordered selected workspace inputs, canonical `beadyard_id`, destination schema HEAD, approved conflicts and readback. Freeze source writers for cutover. No old source revision or static hash capture substitutes for this plan. |
| Existing Git config publication | [`docs/HQ.md`](../HQ.md) documents Git HQ `fleet.yaml` edits and explicit `bh hq push`; `config_store.py` routes mutations by the selected HOST binding. Git HQ remains compatible when selected. | Git and SQL behavior are covered by the backend selector and round-trip fixtures. | After a real SQL selection, verify no routine config writer still publishes fleet/workspace configuration to the old HQ. `bh hq push` can also carry HQ-origin Beads data; do not disable or redirect that independent channel until its data dependencies have a proven durable path. No such live writer-stop evidence exists in this assessment. |
| Latest-authority return to Git | [`hq_seed.py`](../../src/beadhive/hq_seed.py): `export_latest_to_signed_git`, `plan_git_mirror`, `install_git_mirror`; [`hq_transition.py`](../../src/beadhive/hq_transition.py): `verify_writer_suspension`, `receipt_for_export`, `verify_git_export_lineage`; [`config_store.py`](../../src/beadhive/config_store.py): `save_host_after_verified_export`. A normal `hq.sql.enabled: false` edit cannot bypass the guarded rollback. | [`test_latest_export_receipt_requires_exact_signed_projection_and_bound_suspension`](../../tests/test_hq_seed.py); [`test_helper_latest_sql_edit_export_and_interrupted_external_mirror`](../../tests/test_hq_seed.py); [latest Git mirror round trip](../../tests/test_hq_seed_roundtrip_int.py). | Freeze all central publishers using authenticated current grant evidence, export and sign the latest SQL snapshot, compare raw and semantic parity plus identity, install/read back the mirror, then explicitly switch the selector. Preserve SQL history, signed Git export and original private journals. An untouched pre-cutover checkout is not rollback authority. |
| Fresh-host config attachment | [`config_store.py`](../../src/beadhive/config_store.py) and `attach_fleet_config` use non-secret HOST bootstrap/trust metadata and the canonical identity pin. The [migration runbook](dolt-hq-config-migration-runbook.md#a-fresh-host) describes config-only attachment without HQ checkout or HQ GitHub credential; source repository access keeps its own provider requirements. | [`test_config_only_sql_host_has_hq_path_but_no_lease_authority`](../../tests/test_hq_bootstrap.py); [`test_selected_sql_bead_sync_dry_run_needs_no_hq_checkout`](../../tests/test_hq_bootstrap.py); composed E2E evidence above. | On an authorized fresh host, verify config readback with no HQ checkout/GitHub credential and record `CONFIG_READY` only. This assessment does not enroll a production host. |
| Beads store readiness and attachment | [`host_provision.py`](../../src/beadhive/host_provision.py) probes the selected engine and origin; supported `bd bootstrap` and sync paths reuse or hydrate an existing store. The code distinguishes ready, recoverable (`unbootstrapped`), `unpublished`, `unreachable`, `server-down`, `unopenable` and `indeterminate` states rather than trusting directory residue. | [`test_selected_sql_store_readiness_uses_engine_and_origin_facts`](../../tests/test_hq_bootstrap.py); [`test_selected_sql_hydrates_once_then_reuses_engine_store_without_hq_git`](../../tests/test_hq_bootstrap.py); composed E2E verifies a fixture issue revision after hydration. | `BEADS_READY` requires the deployed Beads engine’s authoritative probe and supported attachment/readback. No existing Beads database, history, attachment or remote was changed here. |
| Runtime authority and enrollment/admission | [`hq_control_plane.py`](../../src/beadhive/hq_control_plane.py), [`hq_authority_guard.py`](../../src/beadhive/hq_authority_guard.py), [`hq_beadyard.py`](../../src/beadhive/hq_beadyard.py), `host_lease.py`, and frame eligibility enforce canonical identity, signed current evidence, policy and protected lease checks. | [Composed two-frame lifecycle](fleet-membership-e2e-evidence.md); [`test_committed_signed_runtime_authority_and_separate_frame_grants`](../../tests/test_hq_sql_runtime_int.py); [`test_selected_sql_adopt_release_packup_and_herdr_keep_hive_fence_without_hq_git`](../../tests/test_hq_bootstrap.py). | `AUTHORITY_READY` and `ADMITTED/ELIGIBLE` need current signed production evidence, verified policy/anchors and deployed receiver readback. Synthetic clocks and loopback transports do not establish remote enrollment or production admission. |

### Identity and compatibility contract

The immutable identity is the canonical UUID4 field `beadyard_id` in `beadyard.json`; the filename
is not `beadyard_id`. A new HQ creates this once during explicit setup. Normal reads and
publications never generate or replace it. Git signed config uses carrier domain
`beadhive/fleet-config/v2` and retains the explicit legacy v1 compatibility path. HOST
`hq.beadyard_id` is a pin to the same identity, not a second identity or credential.

Version names describe different layers and must stay distinct:

- Beadhive settings YAML has `SCHEMA_VERSION = 1` ([config
  contracts](../../src/beadhive/modules/config/contracts.py), [versioning
  ADR](config-schema-versioning.md)).
- Fresh dedicated HQ SQL configuration storage is metadata v3 with three config tables; existing
  storage v1/v2 remain readable and are not automatically altered ([provisioning
  contract](../../scripts/hq-config/README.md)).
- Signed Git fleet-config carrier is `beadhive/fleet-config/v2`; the older v1 carrier is a legacy
  compatibility route.
- Signed frame heartbeat uses envelope domain `beadhive/frame-heartbeat/v2` and JSON API
  `frame.beadhive.ai/v1alpha2` ([frame
  schema](../../src/beadhive/schemas/frame/v1alpha2/framelease.schema.json)).
- Package contract-bundle, `docs/schemas/wire` release, frame payload, SQL storage metadata, and
  YAML settings versions are separate. None implies a settings migration or a new v3 wire
  contract.

For legacy HQ identity, use the separately reviewed explicit adoption flow against its original
revision. Do not invent a production UUID or treat the temporary identity in a fixture as actual
HQ adoption. Fresh config attachment carries no secret values; TLS and broker inputs remain
host-local references.

## HQ-origin dependency inventory

Configuration is only one responsibility of the old HQ. The config migration neither restores nor
relocates its Beads database or changes any remote. Current code paths and evidence do not
establish an independently verified replacement and restore path for these items:

| HQ-origin dependency | Relevant source/evidence | Independent durable path and restore proof | Retirement effect |
|---|---|---|---|
| HQ-origin Beads records, comments/events, branches, working state and attachments | [`hq.py`](../../src/beadhive/hq.py), [`backup.py`](../../src/beadhive/backup.py), [`hq_restore.py`](../../src/beadhive/hq_restore.py); the seed inventory says HQ registration and its `hq-` identity must be preserved. | HQ backup and restore mechanisms exist, but this config-cutover assessment has no independently restored copy, complete native readback, or continuity receipt. A JSONL/config export is not a full Beads restore. | Blocking |
| HQ intake, escalations and pending HQ work | [`triage.py`](../../src/beadhive/triage.py), [`escalate.py`](../../src/beadhive/escalate.py), [`hq.py`](../../src/beadhive/hq.py); [`tests/test_triage.py`](../../tests/test_triage.py) and [`tests/test_hq.py`](../../tests/test_hq.py). | These are Beads work items and routing paths; this assessment has no independent replication/replay/restore proof for the complete queue. | Blocking |
| Signer policy, immutable identity, trusted anchors, revocation and replay/custody state | [`hq_beadyard.py`](../../src/beadhive/hq_beadyard.py), [`hq_authority_guard.py`](../../src/beadhive/hq_authority_guard.py), [`hq_control_plane.py`](../../src/beadhive/hq_control_plane.py), [`hq_restore.py`](../../src/beadhive/hq_restore.py); signed authority tests in `tests/test_hq_authority_backend.py`. | Local protected-policy and replay tests exist; replacement-HQ independent restore of keys/anchors, current policy, floors and custody evidence is not proven here. Private keys must remain in their broker/custody system, not copied into config. | Blocking |
| Backups, restore registration, and recovery journals | [`backup.py`](../../src/beadhive/backup.py), [`hq_restore.py`](../../src/beadhive/hq_restore.py), plus seed/mirror intent journals in [`hq_seed.py`](../../src/beadhive/hq_seed.py). | Existing local backup code is not proof of an independent, owner-controlled copy or successful restore. Identify the retention location, hashes, operator and restore procedure; include SQL history, signed Git export, original private journals and policy/custody dependencies. Apply protected 0700 directories and 0600 files; reject inline secrets before capture. Use existing encryption only where data classification requires it; no new key workflow is implied. | Blocking until independently restored |
| Credentials, broker references, SQL grants and listener/server configuration | [`scripts/hq-config/README.md`](../../scripts/hq-config/README.md), `validation.sql`, and HOST `hq.sql` contract. | No live rotation, grants, TLS/server identity, or server configuration restore receipt is part of this assessment. Reader and trusted publisher are distinct; publisher’s Dolt stage/commit capability is branch-wide. | Blocking |
| Git/Dolt replication and authority histories | [`HQ.md`](../HQ.md), [`dolt-hq-config-migration-runbook.md`](dolt-hq-config-migration-runbook.md), `hq_seed.py`, `hq_transition.py`. | Local latest SQL → signed Git export/readback is tested. Production replica consistency, independent history backup and restore of HQ-origin Beads remotes are not qualified. Keep any still-needed Beads replication channel separate from config publication. | Blocking |
| Current fleet/workspace configuration and historical source | [current seed inventory](dolt-hq-current-seed-inventory.md) and [redacted seed evidence](dolt-hq-seed-evidence.md). The latter is a value-free hash/ownership index, not the private migration manifest or an authority snapshot. | The implementation can reconstruct configuration from current committed SQL plus a signed Git export, but this assessment has no live SQL snapshot or independent backup/restore receipt. The current legacy checkout is addressable by `BH_HQ` (default `BH_HOME/hq`); that is a recovery input, not a verified archived copy. | Pending protected snapshot and restore proof |

Do not convert `unknown` or `not proven` into “no dependency.” Retirement requires a named owner,
restricted artifact location, content/commit hashes, restore procedure and successful independent
readback for every remaining HQ-origin item.

## Operator deprecation and cutover checklist

This is a future deployer checklist. It identifies required steps and evidence; it does not
authorize or record their execution.

1. **Freeze and plan from actual source.** Confirm who owns the selected HQ source and freeze
   its config writers for the approved window. Re-run the public value-free migration plan against
   current Git HEAD, staged/dirty/untracked status, exact selected workspace source order and
   bytes, HOST ownership, and current destination. Reject inline secrets before capture. Resolve
   explicit legacy identity adoption and every HOST/fleet conflict before approving the plan. A
   previous capture, the committed seed inventory, or a fixture is not current authority.
1. **Record protected retention.** Before switching, record the exact last Git config source
   revision and a named operator-controlled snapshot location with commit/content hash, owner and
   restore instructions. Restrict raw manifest/journal directories to 0700 and files to 0600. Keep
   the source checkout and signed/SQL receipts available. The documented current `BH_HQ` location
   is not itself an independent snapshot. Do not label the config historical until the
   switch/readback is verified.
1. **Provision and seed the dedicated config store.** Use the reviewed `scripts/hq-config`
   instructions for a fresh dedicated empty schema. Verify native TLS, CA and server name,
   explicit port/root-auth choice, effective reader/publisher grants and broker references. Apply
   the same reviewed source plan and durable original intent to the exact schema parent. Read back
   the committed revision and canonical identity. Do not initialize, move or alter a Beads
   database.
1. **Switch one config authority.** Persist the SQL HOST selector only after exact committed
   readback, preserving the current host identity, keys, Beads engine binding, attachments, clone
   roots, actors, branches and host leases. Verify selected config revision and source/semantic
   parity through normal readers. Prove no old HQ config writer continues publishing Git
   fleet/workspace config. Do not infer this from code or a successful local fixture.
1. **Prove config-only fresh-host attachment.** With non-secret endpoint/trust metadata and
   broker access, verify a host without HQ checkout/GitHub credential reads the seeded config.
   Record `CONFIG_READY`. Separately qualify Beads store readiness (`BEADS_READY`), trusted
   current runtime (`AUTHORITY_READY`), and operator admission/current eligibility
   (`ADMITTED/ELIGIBLE`). Do not re-enroll an existing executor or reset an incumbent lease to
   pass the test.
1. **Prove latest-authority rollback after edits.** Freeze all SQL publishers using signed,
   current grant evidence and clean Dolt stage. Export the latest committed SQL docs and same
   identity to the supported signed Git layout. Compare source/current parity, identity, revision
   lineage and replay/custody floors; install and read back the Git mirror. Only then use the
   guarded HOST selector to switch. Retry an uncertain export with the original intent/heads.
   Never point rollback at an untouched stale checkout.
1. **Mark the old config historical only after cutover proof.** Record the old source revision,
   the immutable retained snapshot URI/path and digest, central committed revision, fresh-host
   readback, stopped config writers, export/rollback receipts and effective credentials/grants.
   Preserve Git mode for other fleets. Do not archive/delete the repo or revoke credentials as
   part of this config assessment.
1. **Resolve all retirement dependencies independently.** For each HQ-origin row above,
   demonstrate an owner-controlled durable path, independent restore, content/readback
   verification and continuity result. Keep `REPOSITORY_RETIREMENT_NOT_READY` until production
   enrollment/admission and every remaining HQ-origin dependency have qualified paths. A later
   retirement requires its own explicit deployment decision.

## Related decisions and evidence

- [Dolt-first cutover ADR](dolt-first-hq-config-cutover-adr.md) — source selection, authority
  boundary and no-retirement scope.
- [HQ config seed and rollback runbook](dolt-hq-config-migration-runbook.md) — supported
  plan/apply and latest-authority return-to-Git steps.
- [Current seed ownership inventory](dolt-hq-current-seed-inventory.md) and [redacted seed
  evidence](dolt-hq-seed-evidence.md) — value-free source inventory; neither is a substitute for a
  new protected migration manifest.
- [Public seed/bootstrap source](../../scripts/hq-config/README.md) — fresh SQL config schema and
  grants; no deployment is performed by the resources.
- [Final composed E2E proof](fleet-membership-e2e-evidence.md) — isolated signed lifecycle, config
  bootstrap and boundaries.
- Managed readiness implementation is reviewed in its own bead; `bh-yka1n` operator-documentation
  edits follow the nested molecule and must not assert production facts absent deployment
  receipts.
