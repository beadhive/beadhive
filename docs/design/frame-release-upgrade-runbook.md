# Reviewed SQL frame release upgrade (pending and active)

`bh host release-upgrade plan|apply|check <frame>` rotates a SQL incarnation to
a newly measured release while preserving frame ID, host UUID, canonical HQ ID,
substrate instance, signer and capabilities. It advances the frame epoch,
creates a fresh principal route and resets accepted evidence for the new
incarnation. Two exact shapes are supported, selected by the protected state
that the reviewed `--expected-revision` pins:

- a **pending** candidate without an active incarnation (steps 1-7 below). It
  stays pending and needs normal admission; the command does not admit work.
- a **sole active** incarnation ([Active frame rotation](#active-frame-release-rotation)).
  It stays active (and keeps its cordon bit) at the new epoch; it is eligible
  again only on fresh authenticated evidence for the new digest. Its hive lease
  and every claim fenced by that lease survive. The safety argument is in
  [active-frame-release-rotation-adr.md](active-frame-release-rotation-adr.md).

Inside a release range an in-range upgrade needs none of this:
see [Release ranges](#release-ranges-in-range-upgrades-without-rotation).

**Routes.** Setting a release range (`bh hq authority release-policy`) works on both `hq.route:
api` and `hq.route: sql`; see [Set a range on a frame](#set-a-range-on-a-frame). Rotation
(`bh host release-upgrade`) has no api route: it needs the SQL operator binding, so on a host
that is `hq.route: api` run it with `BH_HQ_ROUTE=sql` and the SQL operator settings.

Quarantined, draining/drained/parked, live or unreviewed emergency, and
coexisting active/candidate states are explicitly unsupported. Do not retire or
remove identity records to evade this restriction.

0. Preflight: run `BH_HQ_AUTHORITY_MIN_REMAINING=6h bh hq authority check` (add `BH_HQ_OPERATOR_SETTINGS=<file>`
   from an off-host operator). It must exit 0; an expired or soon-expiring authority is rebound first
   ([HQ: Authority modes](../HQ.md#authority-expiry)).
1. Keep the enrollment marker, UUID, canonical HQ and frame signing key intact.
   Measure and review the corrected installed artifact's release ID and SHA-256
   digest and its conformance profile. Record the current runtime authority
   revision, candidate epoch and approved old release digest. Authority must be
   current; an expired pending grant can be renewed by this explicit operator
   transition, but an expired authority carrier must first be restored through
   its supported operator publication path.
2. Through the separately credentialed config publisher, prepare and publish
   the canonical `hosts/<uuid>.yaml` with the new release and explicit
   `state: pending`. Preserve identity and capabilities. Keep the complete
   ordered snapshot and all unrelated documents. The existing typed
   `SqlFleetConfigRevisionStore.publish_snapshot(documents,
   expected_revision=<original-config-head>)` API validates and publishes that
   config with its original CAS; `bh hq push` does not publish SQL configuration.
   Record the resulting committed config HEAD. Config publication alone cannot
   replace accepted registration evidence or admit a frame.
3. Review a plan using the exact current inputs and a finite candidate expiry
   strictly in the future, at most 24 hours away:

   ```sh
   bh host release-upgrade plan <frame> \
     --expected-revision <runtime-head> --expected-host-id <uuid> \
     --expected-epoch <old-epoch> --expected-release <old-sha256-digest> \
     --expected-config-head <prepared-config-head> \
     --release-id <new-release-id> --release-digest <new-sha256-digest> \
     --profile <measured-profile> --config-revision <canonical-hive-policy-revision> \
     --candidate-expires-at <unix-seconds>
   ```

   The JSON plan identifies the new epoch, principal, inbox table, authority and
   `plan_sha256`. The config revision is the declared frame policy revision;
   it must match the intended canonical hive policy to permit later intake.
4. On the SQL server, explicitly provision the plan's new account and inbox
   using `hq_sql_runtime_schema.inbox_ddl(principal, epoch)` and the existing
   least-privilege frame grants. Broker credentials must match that exact new
   principal. Preserve the old principal registry, inbox, accepted registration,
   receipts, observer floors and results. Do not insert or edit protected
   registry rows: the signed apply operation installs the new route and empty
   observer floor transactionally. Account/DDL provisioning is separate from
   this operator publication and cannot itself authorize work.
5. Provisioning advances the runtime HEAD, so run `check`, re-plan at the
   post-provision head (step 3 with the new `--expected-revision`), and review
   that plan. Then run action `apply` with the re-plan's arguments, adding
   `--plan-sha256 <re-plan-digest> --operator-key <approved-key> --confirm`.
   The separately credentialed authority writer rechecks the original runtime
   and config revisions, complete canonical manifest, stable identities,
   preserved grant history, new route and finite expiry inside its publication
   transaction; it verifies the operator signature. Any changed input requires
   a new plan. Replaying the old request cannot rotate the new incarnation.
   If the commit acknowledgment is uncertain, use `check` and inspect the
   protected authority before retrying; do not manufacture another epoch.
6. Update only the HOST runtime broker account binding to the reviewed new
   principal. Preserve the existing frame signing key and all identity pins.
   Read back with `bh host release-upgrade check <frame>` and verify the new
   epoch, release and pending state. Previous grants and their recorded receipts
   remain in signed `release_upgrade_history`; SQL evidence remains immutable
   under its old epoch. Archives authorize no runtime principal.
7. Publish new signed registration matching the prepared canonical manifest,
   then at least three consecutive fresh, accepted heartbeats binding the new
   epoch, release, profile and policy revision. Old evidence cannot satisfy the
   new incarnation. Complete the normal reviewed `bh host admit plan|apply|check`
   flow. Verify config, authority, hive readiness and host eligibility before
   enabling recurring sender/receiver services.

## Release ranges: in-range upgrades without rotation

Since 0.29.0 a SQL frame grant can admit a **range** of releases instead of one pinned release
(`bh-vfrem`, [frame-release-range-adr.md](frame-release-range-adr.md)). Inside the range an
upgrade is an install and a daemon restart: no epoch advance, no new principal, no operator key,
no ineligibility window beyond the restart. Everything outside the range, and every grant without
a policy, keeps the full rotation below. Ranges are opt-in: a grant has no `release_policy` until
the operator signs one, and an HQ without the catalog behaves exactly as before.

What admits a release under a policy: the frame's measured digest must have an **active** row in
the signed release catalog, that row's version must equal the version the frame reports, and the
version must satisfy the grant's spec. The catalog row is verified at import against the release
workflow's GitHub attestation, so a frame cannot claim a version it did not build.

### Requirements, in order

1. **Every frame reads 0.29.0 or later first.** `MIN_RELEASE_POLICY_READER` is `0.29.0`. Readers
   on 0.28.4 or older require the exact `desired` key set, and every reader validates every
   record, so one policy on one frame makes the whole authority state unreadable to them. This is
   not per frame: upgrade **every** frame in the fleet first, by the ordinary rotation below.
   `release-policy plan` refuses while any frame attests an older release (no override) or an
   unknown one (`--allow-unknown-readers` accepts that risk). Where the attested release comes
   from depends on the route, and the same read feeds the downgrade guard:
   - **SQL route:** the carrier your HQ uses, not the authority record: the frame's session
     evidence row (`hq-server-session-row`) while it is fresh by the committed `evidence_ttl_s`,
     the newest verified signed beat in its inbox (signed liveness), or, for a frame that renews
     through hq-service with no inbox, its newest accepted beat (the receipt on its floor,
     verified against the grant's key), each only for the grant's exact current incarnation
     and AS OF the verified runtime head. The legacy receipt in the authority record is the
     fallback for the Git/receiver carrier. A frame is `unknown` only when none of these names a
     release (never reported, unmeasured, stale evidence, a previous epoch or incarnation, or a
     beat that does not verify). A stale evidence row never wins over a newer beat.
     Evidence freshness is the row's age by the HQ server's clock, read in the same statement
     (`TIMESTAMPDIFF` against `UTC_TIMESTAMP(6)`), so the operator's own clock skew cannot make
     a stale row fresh. When the evidence row is stale, the next carrier is consulted, so an
     older accepted signed beat of the same incarnation can attest the release. That beat is
     verified against the grant's key and bound to the current incarnation; it is not a
     fail-open, but the release it names can be older than the frame's latest evidence.
   - **api route:** hq-service reads the newest verified signed beat of an inbox-routed
     incarnation, then that legacy receipt. It does **not** yet attest session-only frames:
     see [the current limitation](#release-policy-api-unknown-readers).
2. **A SQL (`dolt-server`) HQ.** The Git-backed HQ refuses `release_policy`. Both routes publish
   into the SQL HQ; on the api route hq-service holds the SQL access and the operator host needs
   none.
3. **The catalog is provisioned and has a writer** (next section).
4. **`beadhive[release-verify]` on the host that imports** (best-effort uv fallback:
   `uv tool install --force 'beadhive[release-verify]'`). Frames never need it.

### Provision the catalog (once per HQ)

Server-local, with the administrative operator settings file (an `hq.sql.authority_writer` that
holds `CREATE` and `DOLT_ADD`/`DOLT_COMMIT`, the same file session provisioning uses):

```sh
BH_HQ_OPERATOR_SETTINGS=<admin-settings> bh hq release-catalog provision
```

It creates and commits the empty `hq_release_catalog` table and prints
`{"created": true, "head": "<runtime head>"}`. A repeat run prints `"created": false` and writes
nothing. It refuses a dirty working tree. The restore floor accepts that one commit, and both the
head before and after must verify. Then create the INSERT-only writer with
`catalog_account_statements` (TLS-required, host-pinned) and bind it as `hq.sql.release_catalog`
in the settings file used for imports. That credential is not the authority writer and holds no
operator key. Details: [HQ: The signed release catalog](../HQ.md#release-catalog).

### Import a release

On an `hq.route: api` host, `import` and `verify` go through hq-service, and `import` is signed
with the operator key named by `BH_HQ_OPERATOR_KEY`
(`BH_HQ_OPERATOR_KEY=<key> bh hq release-catalog import 0.29.1`). `provision` and `revoke` have no
api route. The SQL route form is:

```sh
BH_HQ_OPERATOR_SETTINGS=<catalog-settings> bh hq release-catalog import 0.29.1
```

This fetches the wheel from PyPI and its Sigstore bundle from GitHub's attestation API (keyed by
the wheel's sha256), verifies the bundle, **recomputes** the measured digest from the wheel, and
appends one row. Air-gapped: add `--wheel <file> --bundle <file>` and, for offline verification,
`--trusted-root <trusted_root.json>`. One active digest exists per version; a second one is
refused until the first is revoked. `bh hq release-catalog verify --all` re-checks every stored
bundle without fetching. With `hq.release_catalog.auto_import: true` a host daemon imports each
new PyPI release itself, but only after the first release was imported by hand.

### Set a range on a frame

Reviewed and operator-signed, like a grant change, but it does **not** advance the epoch. The
command is the same on both routes:

```sh
bh hq authority release-policy plan  --frame <frame> --spec '0.29.x' --operator-key <key>
bh hq authority release-policy apply --frame <frame> --spec '0.29.x' \
  --plan-sha256 <digest from plan> --operator-key <key> --confirm
```

`plan` writes nothing. `apply` computes the plan again, refuses unless its digest is the one you
reviewed, then signs and publishes at that head; a head that moved means planning again. The
two routes compute different digests, so plan and apply on the same one, with the same
`--allow-downgrade` / `--allow-unknown-readers` flags.

This host's `hq.route` picks the route (`BH_HQ_ROUTE`, then `hq.route`, then `hq.mode: api`,
else `sql`). There is no fallback between them.

| | `hq.route: api` (recommended for signed publication) | `hq.route: sql` |
|---|---|---|
| Builds the record | hq-service, from your plan request | `bh` on the operator host |
| Checks your signature before publishing | hq-service, with its own operator public key, over the bytes of the record it built | the same `bh` process that signs, against `hq.sql.runtime_operator_public_key` |
| Operator host holds | an `hq.api` client identity; no SQL credential | the SQL authority-writer credential |
| No `--operator-key`, trusted mode | refused unless the fleet is trusted and, from hq-service v0.1.4, the current authority is not operator-signed | publishes unsigned, even over an operator-signed authority |

Readers in signed authority mode verify the signature whichever route published it.

#### The api operator seat (recommended) {#release-policy-api-route}

Use this seat for signed publication: the signature is checked by the service that writes, not
only by the process that holds the key, and the operator host needs no SQL write credential. It
needs:

- `hq.route: api`, or `BH_HQ_ROUTE=api` for one command (`bh config get hq.route --scope host`
  shows the configured value);
- `hq.api.url` or `hq.api.unix_socket`, and the client identity the Gateway binds as `kind:
  operator` with `lifecycle:operator` (plan and apply) and `lifecycle:read` (the
  `current_spec` read);
- the `hq.api` trust pins `operator_public_key`, `floor_path`, `initial_revision`,
  `backend_identity` and `generation` ([UPGRADING](../UPGRADING.md#new-and-changed-configuration-keys)).
  bh verifies the current grant under them; if it cannot, `current_spec` is `"unknown"`;
- hq-service v0.1.0 or later (v0.1.4 for the protection of an operator-signed authority in
  the table), started with `-operator-apply` (without it every apply is refused
  `operator_apply_disabled`);
- `--operator-key`: the Ed25519 private key whose public half hq-service holds as
  `-operator-key`. A signed fleet requires it. In a trusted fleet pass it too: the apply is then
  signed, and the authority stays operator-signed ([HQ](../HQ.md#publish-manifest),
  "Keeping a trusted fleet signed").

On an api host `--operator-settings` only supplies `hq.authority_mode`; the SQL binding in the
file is never opened. A refusal shows hq-service's code and reason. It does not name the frames
that a reader guard counted.

If `current_spec` is `"unknown"`, do not read it as "no policy". Fix what
`current_spec_unknown_reason` names and plan again before you apply. `apply` does not require a
known `current_spec`: it replaces whatever the grant holds.

#### The SQL route

With `hq.route: sql` (the default), the operator host needs the SQL authority-writer binding
(`hq.sql.authority_writer`, usually in the file named by `--operator-settings` or
`BH_HQ_OPERATOR_SETTINGS`). On a host that is `hq.route: api`, selecting SQL takes
`BH_HQ_ROUTE=sql` as well as that file. In signed authority mode `apply` requires
`--operator-key`.

#### Current limitation: session-only frames on the api route {#release-policy-api-unknown-readers}

**hq-service does not yet report an attested release for a session-only incarnation** (one with
no signed inbox, which is what a fresh api join gets), however healthy the frame and its beats
are. This is a server defect, reported to hq-service as `bh-hq-4ze`, and present through
v0.1.6. Until the fix is released and deployed:

- Such a frame is `unknown`. (If its grant record still carries a legacy receipt, the guard
  judges the release recorded there instead, which may not be what the frame runs now.)
- The reader guard covers every active and candidate grant, so one such frame anywhere in the
  authority refuses any plan that sets a range, with `release_policy_reader_unknown`. On the api
  route those plans still need `--allow-unknown-readers`. `--spec none` is not affected.

**The waiver turns a safety guard off. Do not treat it as a routine flag.**

- It waives **every** unknown frame at once, including one that is unknown for a real reason.
- A frame that actually runs a release older than 0.29.0 cannot read an authority that holds
  **any** `release_policy`. It loses the whole authority state, not just its own grant.
- If the target frame is unknown, the downgrade guard does not run for it:
  `attested_release: null` with `downgrade: false` means "not checked", not "safe".

Before each use:

1. Take every frame that holds an active or candidate grant, not only the target.
2. On each frame host, read the release its `bh` services actually run (`bh --version` from the
   environment those daemons use) and confirm it is 0.29.0 or later. If you cannot check a
   frame, do not waive.
3. Compare the target frame's release with `proposed_spec` yourself.
4. Then plan **and** apply with `--allow-unknown-readers`, for that one publication.

If a frame stops reading the authority afterwards, upgrade it, or drop the ranges with `--spec
none` (no reader check). A reader that old stays unable to read it while **any** grant holds a
policy.

`--spec` takes PEP 440 or shorthand (`0.29.x`, `~0.29`, `^0.29.2`, `0.28.2 - 0.28.6`, `1.x`) and is
normalised before signing. The plan JSON prints two separate fields (`bh-mxv7o`; they replace
`stored_spec`):

| Field | Meaning |
|---|---|
| `proposed_spec` | Your `--spec`, normalised: what `apply` **would** publish. It says nothing about the grant today. `null` means the plan drops the policy. |
| `current_spec` | The spec the grant **holds now**, read from verified authority at the plan's head. `null` means the grant has no release policy. `"unknown"` means bh could not read it; `current_spec_unknown_reason` says why. `unknown` is not `null`. |

`apply` prints the same two fields, still describing the plan you reviewed: there `current_spec` is
the spec **before** this publication, and `revision` is the new head. On the SQL route the plan also
carries `release_policy` and `previous_policy`, the whole policy objects the plan digest covers.
On the api route it carries `release_policy` (the proposed object) only, and bh reads
`current_spec` from the signed authority that `GET /config` returns (`lifecycle:read`). In
trusted authority mode that read, like every other, is checked against the restore floor but not
the signature.

Read `proposed_spec`: npm's caret on
`0.x` fixes the minor. The frame's current `desired.release` becomes the policy's **reference
release** and must satisfy the spec. Prereleases are never admitted unless the spec names one.

The **downgrade guard** refuses a spec that excludes the frame's attested release while admitting
lower ones. `--allow-downgrade` accepts that deliberately. `--spec none` drops the policy and
returns to the exact pin on the reference release. A frame running a different in-range patch is
then ineligible, so move it back to the reference first, or rotate.

### Upgrade within the range

On the frame host, with the new release already imported, first ask the running `bh` whether the
grant admits it, and continue only on exit 0
([what that does and does not prove](../FRAME-FLEET-MEMBERSHIP.md#ask-before-switching-bh-host-release-check)):

```sh
bh host release-check 0.29.1         # add --digest sha256:<measured> to judge the exact artifact
bh host runtime stage 0.29.1   # then switch + confirm; frames: manual --rollout (adopt 8.3)
bh host eligible <frame> --hive <hive>
```

The next beat reports the **measured** release. `heartbeat_report` refuses to report only when the
installed release is outside the spec or not an active catalog row, and says which. The committed
host manifest is not rewritten for an in-range patch; it stays at the reference. A fleet may now
run mixed in-range patches; check every reader's release before any change to a fleet-document
field (`bh-71wk9`).

A proposed replacement for the install-and-restart step above, with an atomic release pointer,
a health-gated switch, automatic rollback and a fleet rollout through cordon and drain, is in
[host-runtime-release-pointer-adr.md](host-runtime-release-pointer-adr.md) (`bh-yc4ooz`,
Proposed).

### Revoke a release

```sh
BH_HQ_OPERATOR_SETTINGS=<catalog-settings> bh hq release-catalog revoke 0.29.1 \
  --reason 'compromised build host'
```

This appends a tombstone; nothing is edited. Every frame running that digest turns ineligible at
its next evaluation. A PyPI yank never revokes: it is a separate operator decision. Recover by
installing another in-range, active release and restarting. No rotation is needed. A revoked
digest cannot be re-activated.

### When rotation is still required

- The target release is **outside the spec**. The reference must satisfy the spec, so widen the
  range first (`release-policy apply` with a spec admitting both), or drop it (`--spec none`),
  rotate, and set the range again. A rotation keeps `release_policy` and replaces the reference.
- The conformance **profile** changes, or a frame moves between exact pin and policy in a way that
  changes its profile.
- The frame has no policy (every Git-HQ frame, and any SQL frame not opted in).
- **Emergency admission** stays pinned to the exact release authorised at the time.
- A frame on a release **older than 0.29.0** cannot read a policy at all; it is rotated, never
  ranged.

### Admit and re-provision use the reference release

`admit` (Git and SQL) still pins the first beat (the release the frame runs) to `desired.release`
exactly. That is fine for a fresh grant, whose reference the operator chooses. An already-upgraded
in-range host cannot be re-admitted as it stands: **admit or re-provision a host on the grant's
reference release, or re-plan the reference** (rotate to the new release as the reference) first.

The registration's release is informational (`bh-qe7a5u`). A registration is immutable for its
incarnation, so after an in-place upgrade it still names the release the frame registered on.
Ordinary admit and hive lease adoption (the SQL receiver and the Git receive guard) judge the
running release against the grant, as emergency admission does since `bh-4y946b`, and accept a
registration release that equals it or is a strictly older plain version (`0.29.1` under a frame
running `0.53.1`). A registration naming a newer release than the one running (a downgrade), the
same version on another digest, a pre-release or other non-numeric id that differs, or no release
at all is still refused. Accepting a new registration still requires its release to be the grant's.

### Factory dogfood (operator-approved, not yet run)

The acceptance for `bh-vfrem` is to move the factory frame from one in-range patch to the next
with no grant change and no rotation. Rehearse every step on `beadhive-scratch` first, and take
the shown evidence at each step. Let `A` and `B` be two consecutive published patches of one
minor, both built by the attested release workflow, with `A` at least 0.29.0.

1. **Gate.** `BH_HQ_AUTHORITY_MIN_REMAINING=6h bh hq authority check` exits 0. `bh host list`
   shows no cordoned or draining frame and the lease guard of
   [Active frame release rotation](#active-frame-release-rotation) step 3 holds.
2. **Bring every frame to `A` by rotation** (the existing procedure below), factory last.
   Evidence: `bh host release-upgrade check <frame>` per frame shows `release.id` `A`.
3. **Provision and bind.** `bh hq release-catalog provision`, then bind `hq.sql.release_catalog`.
   Evidence: the printed head, and `bh hq authority check` still exit 0.
4. **Import `A`, then `B`.** `bh hq release-catalog import A`, `import B`, then `verify --all`.
   Evidence: two `inserted` results and a clean verify.
5. **Set the range on the factory frame only.** `release-policy plan --spec '<minor>.x'`; review
   `proposed_spec`, `current_spec` (`null` on a frame with no range yet),
   `epoch_advanced: false`, `downgrade: false`; `apply` with the digest.
   Evidence: epoch unchanged in `release-upgrade check`, and the frame still `ELIGIBLE`.
6. **Upgrade the factory to `B` in place.** `bh host runtime stage B`, then `switch` and `confirm`
   (on a frame, the manual `--rollout` path in [adopt runbook
   8.3](../runbooks/adopt-release-pointer.md#83-a-later-switch-the-manual---rollout-path)); the old
   `uv tool install --force 'beadhive==B'` is only the best-effort fallback for a host not on the
   release pointer.
   Evidence: `bh host eligible <frame> --hive <hive>` is `ELIGIBLE` with measured release `B`;
   the grant revision and epoch are identical to step 5; no operator key was used.
7. **Rollback proof (scratch only, not the factory).** Revoke `B`, observe ineligibility,
   reinstall `A`, observe `ELIGIBLE` again with no rotation.
8. Record the evidence on `bh-vfrem`. Abort at any step by `--spec none`; the frame returns to
   the exact pin on `A`, so keep `A` installed until step 6 is accepted.

## Active frame release rotation

Use this to move an admitted, active frame (for example the factory frame) onto
a newly installed, measured `bh` release. The operator key never goes to the
frame: plan/apply/check run in the operator's separately credentialed HOST
binding (`hq.sql.authority_writer`, `runtime: null`).

1. **Measure.** In the new installed environment (not an editable checkout):

   ```sh
   <new-env>/bin/python -c 'import json; from beadhive.release_measurement import installed_release; print(json.dumps(installed_release()))'
   ```

   Review the `id` and `digest` only. Do **not** run `bh host heartbeat-report`
   from the new environment to preview the profile: it refuses by design while
   the installed release digest differs from the admitted grant's
   (`installed release differs from reviewed grant`, category `release`), and
   before the rotation it always does. Take `--profile` for step 5 from the
   admitted profile that `bh host release-upgrade check <frame>` reports in
   step 2, unless the new release changes conformance. Only then is the profile
   a deliberate, reviewed change. Keep the old environment installed until step
   9: it is the rollback target.
2. **Read the current authority.** `bh host release-upgrade check <frame>`
   prints `revision`, `state: active`, `authority` (`holder_identity`,
   `epoch`, `config_revision`) and `release`. Record them. The authority must be
   current; renew it through its ordinary operator path first if it expires
   within the procedure.

   `check` (like `plan` and `apply`) needs the off-host `hq.sql.authority_writer`
   binding: run it from an operator host with `BH_HQ_OPERATOR_SETTINGS=<file>`
   (a `--operator-settings` flag arrives in 0.23.0; see
   [HQ: Rebinding from an operator host](../HQ.md#authority-laptop-renew)). From a
   frame host without that binding it refuses with "separate authority writer
   capability unavailable".
3. **Budget the lease window.** From step 4 until the first accepted beat at
   the new epoch (step 8) the frame is ineligible, so it neither takes new
   claims nor renews its hive lease. Do not cordon the frame first (a cordoned
   frame cannot renew). Begin only when the guard for your lease mode holds:

   - **Legacy (expiring) leases:** more than the window is left on the lease
     (`bh host list --lease-hive <prefix>`; default TTL 30 minutes).
   - **Session or signed-heartbeat liveness:** `expires_at` is advisory, so the
     time left proves nothing. Instead, (a) the frame passes
     `current_hive_lease_holder` in `bh host eligible --hive <prefix>` (a frame
     on a pre-fix release shows it holds the lease row in
     `bh host list --lease-hive <prefix>`); (b) the hive's
     `managed_repos[].frame_policy.evict_after_s` exceeds the planned window
     (read it with `bh config get managed_repos` and take the hive's
     `frame_policy`); and (c) no other frame is placed on or eligible for that
     hive (`bh host eligible <frame> --hive <prefix>` per candidate), so
     nothing can take over during the window.

   Why: under these modes expiry is only a failover hint; the real exposure is
   protected takeover once the frame's liveness evidence is older than
   `evict_after_s`.

   Claims already in flight keep finishing: their incumbent lease read accepts the
   reviewed predecessor.
   `BH_FRAME_HEARTBEAT=advisory` does not cover this window: it waives only
   the `authenticated_fresh_heartbeat` predicate. With no beat at the new epoch
   there is no lease evidence, so `current_frame_incarnation`, `release_matches`
   and the other lease-derived predicates still fail and the frame stays
   ineligible.
4. **Prepare config.** Through the separately credentialed config publisher,
   publish the canonical `hosts/<uuid>.yaml` with the new `release` and
   explicit `state: active`, identity and capabilities unchanged
   (`SqlFleetConfigRevisionStore.publish_snapshot(documents,
   expected_revision=<original-config-head>)`, complete ordered snapshot).
   Record the committed config HEAD.
5. **Plan** with the exact current inputs; for an active frame
   `--candidate-expires-at` is the plan's finite expiry (strictly future, at most
   24 hours) and is not stored on the admitted grant:

   ```sh
   bh host release-upgrade plan <frame> \
     --expected-revision <runtime-head> --expected-host-id <uuid> \
     --expected-epoch <current-epoch> --expected-release <current-sha256-digest> \
     --expected-config-head <prepared-config-head> \
     --release-id <new-release-id> --release-digest <new-sha256-digest> \
     --profile <measured-profile> --config-revision <current-policy-revision> \
     --candidate-expires-at <unix-seconds>
   ```

   Review `rotation: active`, `state: active`, `old_epoch`/`new_epoch`, the new
   `principal`/`inbox_table`, the unchanged identity in `authority` and the
   `plan_sha256`. Any changed input (runtime head, epoch, release, config head)
   refuses; re-plan instead of editing.
6. **Provision** on the SQL server the plan's new account and inbox with
   `hq_sql_runtime_schema.inbox_ddl(principal, epoch)` and the existing
   least-privilege frame grants (as in pending step 4). Leave the old account,
   inbox, registry row and evidence in place. Provisioning commits to the
   runtime database, so it **advances the runtime HEAD**: the step 5 plan's
   `--expected-revision` no longer matches and `apply` would refuse it.
7. **Check, re-plan, review, apply.** Do not apply the step 5 plan, and do not
   repeat its arguments with action `apply`.

   1. Run `bh host release-upgrade check <frame>` and record the new runtime
      `revision` (the post-provision head). The `epoch`, `release` and
      authority must be unchanged.
   2. Re-run `plan` (step 5) with `--expected-revision <post-provision-head>`
      and every other argument as before. Review the new `plan_sha256` and the
      same `new_epoch`, `principal` and `inbox_table`.
   3. Review the re-plan, then run action `apply` with the re-plan's
      arguments, adding `--plan-sha256 <re-plan-digest> --operator-key
      <approved-key> --confirm`. The digest from the pre-provision plan is
      refused.

   The authority writer recomputes the transition inside its transaction from
   the runtime and config heads and refuses any difference. On an uncertain
   acknowledgment run `check` before anything else: a new `epoch` and
   `release` mean it committed; never re-plan to "retry" a committed rotation.
8. **Cut over the frame.** Update only the frame HOST runtime broker binding to
   the plan's new principal, keeping the signing key and identity pins. Restart
   the frame's services (host daemon, frame bridge, heartbeat sender) on the new
   environment. Publish a new signed registration and heartbeats. Verify with
   `bh host release-upgrade check <frame>` and `bh host eligible --hive
   <prefix>`: every predicate, including `release_matches`, must pass on the new
   digest. Claims minted before the rotation stay valid because the lease epoch
   does not change. Do not expect a renewal to rebind the lease to the new
   grant: in signed liveness mode nothing renews the lease (`renew_if_due`
   returns without a round trip), so the lease stays bound to the grant
   that minted it and survives only through `same_incumbent_after_rotation`. That
   helper accepts the lease when (a) an archived `active` grant in
   `release_upgrade_history` equals its authority, or (b) it matches the current
   record's identity lineage: an active, non-emergency grant whose `frame_id`,
   `holder_identity`, `instance_ref`, `key_fingerprint`, `audience` and
   `beadyard_id` equal the lease's (a lease minted before the beadyard binding
   may lack `beadyard_id`), with a strictly lower epoch and no other difference
   than `epoch`, `config_revision` and `candidate_expires_at`. Path (b) keeps the
   lease after the bounded archive (`HISTORY_LIMIT`, 16) has dropped the minting
   grant; it never revives the old epoch's principal. In the legacy receiver mode
   the next lease renewal does rebind it.
9. **Retire the old environment** only after the frame is eligible and its
   lease has renewed. The old principal can no longer publish (no current grant
   names its epoch); disabling that SQL account is optional hygiene and must not
   delete its evidence.

**Rollback.** There is no rewind: epochs only advance and the old principal stays
dead. To go back, run steps 2-8 again with the previous measured release as the
target (republish the manifest with that release, plan, provision a new
principal, apply, cut over to the old environment). The frame lands on a new
epoch with the old digest, its lease and claims carry over the same way, and both
rotations remain in the signed archive. If the lease lapsed during a window, the
frame re-adopts at a new lease epoch and in-flight claims refuse their bead write
with the stale-claim message. The code is not lost: re-ack with `bh work claim`
and submit again.

## Session-only provisioning on 0.24.3

This runtime repair targets package patch 0.24.3. Its reviewed optional CLI
provisioning inputs are recorded in the independent additive wire 2.7.0 contract;
existing rotation inputs retain their order and behavior.

Use `bh host release-upgrade check <frame> --operator-settings <settings>` to
read both the runtime `revision` and the verified `canonical_config_head` and
`canonical_release`. Prepare the target manifest through the public CLI before
planning the rotation. The operator settings must include the existing separate
`hq.sql.publisher` credential for configuration publication:

```sh
bh host release-upgrade prepare-config <frame> \
  --operator-settings <settings> \
  --expected-revision <runtime-head> --expected-host-id <uuid> \
  --expected-epoch <current-epoch> --expected-release <current-sha256-digest> \
  --expected-config-head <canonical-config-head> \
  --release-id <target-release-id> --release-digest <target-sha256-digest> \
  --profile <target-profile> --config-revision <target-config-revision> \
  --candidate-expires-at <review-expiry-within-24h>
```

This prints the exact incumbent and target releases and a preparation
`plan_sha256` without writing. Review it, then repeat the same command with
`--plan-sha256 <preparation-digest> --confirm`. Only the selected canonical host
manifest's release changes. Its identity, capabilities, state, remaining fields,
document ordering, and every unrelated document are preserved. Use the returned
`config_head` in the normal rotation plan; the preparation digest is separate
from the rotation plan digest.

The config publisher keeps its original config-head CAS. Separate runtime-writer
and config-publisher credentials do not provide an atomic cross-database CAS:
the CLI checks runtime HEAD immediately before publication and again before
reporting success. A concurrent runtime change refuses and reports the prepared
config HEAD; it never grants authority. If the publication acknowledgment is
uncertain, use public `check` to read back `canonical_config_head` and
`canonical_release`, then review preparation again with the current heads.
An already prepared exact target is an idempotent no-op; never repeat using a
stale preparation digest or infer that a refused acknowledgment means no change.

### Cancel an unapplied preparation {#cancel-an-unapplied-preparation}

If provisioning or `apply` fails after `prepare-config`, the canonical manifest names the
target release, but the authority still admits the old one. To return the manifest to the
admitted release, run `prepare-config` with that release as the target. Use the same
`--expected-*` values (the current runtime HEAD, epoch and admitted digest), the current
`canonical_config_head` from `check`, and `--release-id`/`--release-digest` set to the
**admitted** release. Leave out `--target-route`:

```sh
bh host release-upgrade prepare-config <frame> --operator-settings <settings> \
  --expected-revision <runtime-head> --expected-host-id <uuid> \
  --expected-epoch <current-epoch> --expected-release <admitted-sha256-digest> \
  --expected-config-head <canonical-config-head> \
  --release-id <admitted-release-id> --release-digest <admitted-sha256-digest> \
  --profile <profile> --config-revision <config-revision> \
  --candidate-expires-at <review-expiry-within-24h>
```

The review reports `rollback: true`, the prepared `canonical_release_before` and a
preparation digest. Repeat it with `--plan-sha256 <digest> --confirm`. Only that manifest's
release changes. The authority, its identity and epoch, every other document and every restore
floor stay as they are. No private publisher API, SQL edit or rebind is needed. The same
config-head CAS and runtime-HEAD fences apply as for a forward preparation, so a concurrent
change refuses. An already-restored manifest is an idempotent no-op (`already_prepared:
true`). If the acknowledgment is uncertain, read `canonical_config_head` and
`canonical_release` back with `check`, then review again at that head. `plan` refuses a
rollback target, because returning to the admitted release is not a rotation. A rollback after
`apply` has committed is the [rollback rotation](#active-frame-release-rotation), not this.

For a frame already routed to its session table, `plan`, `apply`, and `check`
report `route: session`, the actual `session_table` and `evidence_table`, and
whether provisioning is complete. The compatibility field `inbox_table` names
the actual session table. By default, a legacy inbox route keeps the existing inbox
provisioning procedure above, and the session provision action refuses that route family
rather than silently changing a reviewed plan.

### Migrate a legacy inbox to session rows {#migrate-a-legacy-inbox-to-session-rows}

To move an admitted legacy-inbox frame to session rows at its next epoch, add
`--target-route session` to **every** `prepare-config`, `plan`, `provision` and `apply`
command of the rotation. The flag is part of the reviewed request, so plan digests with and
without it differ, and neither authorizes the other. `prepare-config` and `plan` then report
`route: session`, `incumbent_route: inbox` and `route_transition: inbox-to-session`, before
the canonical release changes. Frame identity, the signer, the hive lease and its tenure are
preserved as in any rotation. No re-adoption, floor edit or hidden API call is needed. An
unsupported transition refuses at `prepare-config`, for example a next epoch already
provisioned with an inbox. `apply` refuses to register the transition on anything but the
provisioned session/evidence tables. A later rotation of the now-session frame inherits the
session family without the flag.

`prepare-config` and `plan` also print a `preflight` object: for this operator binding, what
each action is still missing, with the grant that satisfies it
([HQ: Runtime SQL privileges](../HQ.md#runtime-sql-privileges)). A remote least-privilege
operator normally has `ready.apply: false` and `ready.provision: false` for a session route.
Run `provision` **and** `apply` with the server-local `--operator-settings`, and keep running
`prepare-config`, `plan` and `check` from the remote operator. `provision` and `apply` refuse
before writing, with the named capability, if their binding cannot inspect triggers and
accounts. A refusal never reports the generic "protected authority publication unavailable".

Use the existing `--operator-settings` file format for server-local provisioning.
Its `hq.sql.authority_writer` credential must have DDL, account creation, and grant
privileges on the isolated HQ server, as listed in
[HQ: Runtime SQL privileges](../HQ.md#runtime-sql-privileges). Use the same server-local
settings for the session-route `apply`. Keep this provisioning credential off the
frame and separate from the ordinary least-privilege authority writer. The
runtime database must already have its committed `frame_*` ignore rule and
liveness policy. Provisioning never initializes or changes those protections.

After reviewing the session plan, repeat its exact arguments with action
`provision`, adding these flags:

```sh
bh host release-upgrade provision <frame> \
  <the exact reviewed plan arguments> \
  --operator-settings <server-local-provisioning-settings> \
  --plan-sha256 <reviewed-plan-digest> --confirm \
  --frame-address <pinned-frame-address> --password-stdin
```

Supply the new account password on stdin through the normal credential workflow.
The command provisions only the reviewed principal's session/evidence tables,
timestamp triggers, pinned TLS account, and required read grants. It cannot
publish an authority grant, admit a frame, or rewrite heartbeat evidence.

Provisioning commits its trigger pair while the signed authority sequence stays
unchanged. All operator, frame, and observer restore floors accept that movement
only after proving a bounded, linear descendant history containing additive
canonical timestamp-trigger pairs at a next frame epoch. Every existing schema
fragment and its metadata stays identical. Added pairs must be absent from the
prior protected principal registry and signed authority records, including
archived grants; they cannot repair stamps on an already authorized incarnation,
even when another frame has the same next epoch. This structural proof can accept
an unused canonical principal's inert timestamp pair. It does not prove that the
principal was reviewed or authorize it: the public provision and apply actions
separately bind the exact planned principal and incarnation to the reviewed
digest, original heads, supported table schema, account, and grants.
Authority, principal registry,
policy, ignore-rule, mixed changes, partial pairs, merges, forks, and rollbacks
refuse. Commit messages supply no proof and no restore floor needs editing.

When `replan_required` is true, record the returned `revision`, repeat `plan`
with that value as `--expected-revision`, and review the new plan digest before
`apply`. Keep all other reviewed expectations. If provisioning was interrupted,
repeat `plan` and `provision` against the currently verified revision. The
command completes missing supported objects and refuses conflicting schemas,
triggers, account bindings, or unrelated dirty state. A successful retry keeps
the existing password, session renewal, and conformance evidence unchanged.
If `provision` refuses with "session provisioning denied (...)", the server-local binding is
missing the named privilege, usually `UPDATE ON <runtime>.* WITH GRANT OPTION`. The runtime
HEAD and authority are unchanged, and the uncommitted trigger fragments and the account are
the partial objects a retry completes. Do not drop them or commit them by hand. Grant the
named privilege, then run `plan` and `provision` again. If the preparation was cancelled in
the meantime, run `prepare-config` for the target first.
If `apply` has already committed, use `check` and cut over to that incarnation;
do not provision another epoch to retry it. If a remote `check` or `plan` refuses with
"restore-floor verification denied" after provisioning, grant that binding
`SELECT ON <runtime>.*` ([HQ: Runtime SQL privileges](../HQ.md#runtime-sql-privileges)). The
message reports a privilege gap, not a rollback. Do not edit a restore floor.

### Activate the reviewed frame credentials through the public CLI

After `apply` and protected `check` confirm the new epoch and principal, perform
this step **on the existing factory frame**, using its published 0.24.3 interpreter.
The daemon uses the configured SQL account; it cannot discover or invent the new
account password. Preserve the old Fnox entries until cutover is verified.

Read the complete local SQL subtree through the public CLI:

```sh
bh config get hq.sql --scope host > sql-before-0243.json
```

Review the existing `runtime.credential` and `reader.credential` references.
For each existing config file/profile, store the provisioned account password
under a **new** approved key through the existing provider. Do not put the
password in an argument, the reviewed JSON, or a diagnostic log:

```sh
fnox --config "$RUNTIME_FNOX_CONFIG" --profile "$RUNTIME_FNOX_PROFILE" \
  set "$NEW_RUNTIME_FNOX_KEY" --provider "$APPROVED_RUNTIME_PROVIDER"
fnox --config "$READER_FNOX_CONFIG" --profile "$READER_FNOX_PROFILE" \
  set "$NEW_READER_FNOX_KEY" --provider "$APPROVED_READER_PROVIDER"
```

Use Fnox's hidden prompt or the approved stdin secret workflow. If both bindings
share the same Fnox config/profile, they may reference the same new entry.
Create a reviewable copy of the complete subtree, changing only each account
username and its credential key. The `NEW_PRINCIPAL` value must match the public
provision/apply/check output:

```sh
"$FACTORY_PYTHON" - "$NEW_PRINCIPAL" "$NEW_RUNTIME_FNOX_KEY" \
  "$NEW_READER_FNOX_KEY" <<'PY' > sql-reviewed-0243.json
import json, sys
with open("sql-before-0243.json") as source:
    settings = json.load(source)
for binding, key in zip(("runtime", "reader"), sys.argv[2:], strict=True):
    settings[binding]["user"] = sys.argv[1]
    settings[binding]["credential"]["key"] = key
print(json.dumps(settings, indent=2))
PY
```

Review the old and proposed JSON. Keep every endpoint, database, TLS/server pin,
backend identity, generation, initial revision, runtime initial revision,
operator public key, and floor path unchanged. Preserve all other SQL settings
and HOST identity fields. The complete subtree write is atomic and requires a
committed config readback using the proposed reader credentials:

```sh
bh config set hq.sql "$(cat sql-reviewed-0243.json)" --json --scope host
bh config get hq.sql --scope host > sql-after-0243.json
"$FACTORY_PYTHON" -m beadhive.heartbeat_sender renew
"$FACTORY_PYTHON" -m beadhive.heartbeat_sender conformance
"$FACTORY_PYTHON" -m beadhive.heartbeat_sender status
```

Require successful exits, a renewal naming the new session table, and fresh
conformant evidence for the exact approved release. These are documented module
CLI entrypoints ([HQ heartbeat sender](../HQ.md)), not private API calls. If
background units still reference the old interpreter, regenerate them with the
published interpreter's `-m beadhive.heartbeat_sender units --install` and reload
the existing systemd/launchd manager using its normal supported workflow. The
reinstall keeps operator-set `HOME`, `WorkingDirectory` and other environment
values, and refuses with a diff rather than dropping a hand-added directive. If the
frame daemon retains old settings, restart it through the existing public
`bh host daemon stop` / `bh host daemon start` commands and its configured
supervisor. Keep the existing frame and hive adoption intact.

Finally use `bh host list --lease-hive bh --json`, `bh host eligible --hive
<factory-hive> --json`, and the normal guarded factory operation from the release
runbook. Require agreement on the current holder, unchanged hive lease/writer
epochs, approved release, fresh session, and conformance. A credential/readback
failure leaves activation incomplete: review the exact bindings and existing
provider access; do not alter restore floors or re-adopt the hive.

## Archive

Each rotation archives the replaced grant (`state` pending or active) with its
authority revision, config head and plan digest in signed
`release_upgrade_history`. A pending incarnation's archive is bounded to 16
upgrades; an active incarnation keeps the newest 16 rotations (older SQL
evidence stays immutable under its own epoch, and epochs never repeat). The
archive cannot contain recursive history.

**16-entry horizon.** `HISTORY_LIMIT = 16` trims the active archive to the newest
16 entries on every rotation. In signed mode nothing renews the lease, so it
stays bound to the grant it was adopted under and survives only while that grant
is still in the archive. Count active-frame rotations per lease: before a 16th
rotation without a renewal or re-adopt, re-adopt the lease deliberately, rather
than let its grant fall out of the archive and force an unplanned re-adopt at a
new lease epoch (which makes in-flight claims refuse their bead write). Ordinary authority publications
preserve it exactly. This API retains the global signer/holder uniqueness rule;
it does not enable general identity reuse, release mutation of an existing
registration, or legacy admission.
