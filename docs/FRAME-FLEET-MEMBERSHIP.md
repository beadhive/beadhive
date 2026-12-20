# Frame fleet membership and HQ configuration

This guide describes the Beadhive frame membership surface and the selected HQ
configuration backend. It covers operator actions and readiness boundaries; it
does not record a production cutover. See the [Frame platform contract](https://github.com/beadhive/frame/blob/main/docs/design/frame-platform.md)
for the upstream contract. The local [heartbeat design](design/signed-host-heartbeats.md),
[eligibility design](design/frame-eligibility.md), and [config cutover runbook](design/dolt-hq-config-migration-runbook.md)
describe implementation details.

## Choose the HQ configuration mode

`hq.mode` selects the fleet configuration source. It does not select the Beads
database, enroll a frame, or admit work. `git` is the explicit compatibility
mode; `dolt-server` reads a committed shared SQL configuration snapshot. A
configured SQL failure is unavailable and fails closed. It never falls back to
Git. The Git HQ repository may still carry HQ-origin Beads records and serve as
the signed config source for fleets that select Git.

The home configuration file is host-local. A SQL reader binding belongs there
as non-secret endpoint, TLS and broker-reference metadata. Do not put a
password, private key or credential payload in YAML:

```yaml
hq:
  mode: dolt-server
  beadyard_id: "<canonical-uuid4-from-beadyard.json>"
  authority_anchor: /var/lib/beadhive/hq/operator-anchor.json
  admission_policy: manual
  sql:
    enabled: true
    reader:
      host: config.example.invalid
      port: 3308
      database: beadhive_config
      user: bh_config_reader
      tls_mode: required
      server_name: config.example.invalid
      ca_file: /etc/beadhive/config-ca.pem
      credential:
        config_path: /etc/beadhive/broker.yaml
        profile: beadhive
        key: hq.sql.reader.password
    floor_path: /var/lib/beadhive/hq-config-floor.json
    backend_identity: "<operator-provisioned-backend-id>"
    generation: "<operator-provisioned-generation>"
    initial_revision: "<32-character-dolt-revision>"
```

This is a shape example, not a deployable endpoint. With the default
`tls_mode: required`, the reader needs native MySQL TLS, CA verification, matching
`server_name`, broker access and the pinned backend/generation/revision floor.
`hq.sql.enabled: false` prepares a binding
without selecting SQL. Configure `hq.sql.publisher` only for the trusted
publisher; runtime, observer and authority-writer principals use their own
separate bindings and grants. The publisher can stage and commit a Dolt branch;
it is not a runtime credential.

The authoritative CLI view is `bh config schema --json`. The generated package
JSON Schema is
[`config-v1.schema.json`](../src/beadhive/schemas/contracts/v2.0.0/artifacts/config-v1.schema.json).
Inspect the installed CLI contract before preparing HOST configuration:

```sh
bh config schema --json
```

These are distinct from the language-neutral `docs/schemas/wire` snapshots.
YAML settings remain schema version 1; fresh config storage uses metadata v3;
the signed Git config carrier is `beadhive/fleet-config/v2` with a v1
compatibility reader; signed heartbeat envelopes use
`beadhive/frame-heartbeat/v2` and the Frame API schema
`frame.beadhive.ai/v1alpha2`. Identity-bound heartbeats use the v2 domain; v1 remains a legacy
compatibility domain for unbound records. None of these is a Beads database migration or a
wire-v3 release.

The one HQ identity is the UUID4 `beadyard_id` field in `beadyard.json`.
Create it once during explicit new-HQ setup; ordinary reads never generate it.
The HOST-local `hq.beadyard_id` is a pin to that identity. A frame also needs its own SSH key:
register the public key with the source forge for both repository authentication and commit
signing, and with the trusted `allowed_signers` policy for signature verification. Keep the
private key on the frame. These
frame credentials and ordinary source-repository access are separate from the HOST's SQL reader,
observer, runtime or authority-writer credentials and broker references. Inspect authority
with `bh hq beadyard --json`; its `legacy`, `pending` and `incomplete` results
identify distinct recovery states. A legacy HQ uses the reviewed explicit
adoption flow against its original revision (Git example:
`bh hq beadyard-adopt --expected-revision <original> --confirm`, plus
`--operator-key <approved-key>` for protected Git). Never mint a replacement
ID to resolve a conflict. See [HQ identity and adoption](HQ.md#canonical-hq-instance-identity).

For Git legacy adoption, bind operator-approved authority explicitly after the
matching identity publication:

```sh
bh hq authority bind-beadyard --expected-revision <authority-revision> \
  --operator-key <approved-operator-key> --confirm
```

The same frame signer must then publish fresh identity-bound registration and
heartbeats. On a protected Git server, the identity-only config advance also
fences the prior hive-policy projection. Run the explicit
`bh hq beadyard-policy-refresh` procedure in [HQ identity and adoption](HQ.md#canonical-hq-instance-identity)
with the original config parent/head, policy digest and complete operator/frame
anchor set. This operator custody step is Git-server-specific. Ordinary reads
never refresh policy trust, and neither command enrolls or admits a frame.

For a new dedicated SQL configuration store, use the value-free plan and
reviewed seed procedure in the [migration runbook](design/dolt-hq-config-migration-runbook.md).
The operator command is `bh hq migrate --to dolt-server` for the plan, then
`bh hq migrate --to dolt-server --confirm --intent <private-journal>` for the
reviewed apply. Use the same protected journal and original inputs if recovering
an ambiguous result. The command is a config-only selector transition; it does
not migrate the Beads database or its remote.
The plan binds the current Git HEAD/status, selected workspace input order and
bytes, HOST-owned values, identity and destination schema parent. Dirty or
changed inputs, conflicts, an unexpected document or a nonempty/dirty
destination require a new plan. The source plan is rechecked at apply time; a
saved hash capture is not authority. Keep HOST identity, private credentials,
workspace root, per-host runtime values, Beads binding and lease state local.

Each frame-managed hive can declare a fleet-owned admission policy under
`managed_repos[].frame_policy`. For example:

```yaml
managed_repos:
  - provider: github
    org: acme
    repo: api
    prefix: acme-api
    frame_policy:
      config_revision: "fleet-policy-2026-10-03"
      requires:
        harnesses: [codex]
        isolation: vm
        max_sessions: 2
      evict_after_s: 900
```

`requires` accepts `isolation`, `trust_zone`, `arch`, `harness`, `harnesses`
and positive `max_sessions`. A committed config change must receive a matching
protected policy projection before frame intake resumes. Omitting
`frame_policy` denies frame intake for that hive; the ordinary config publisher
does not enroll or admit a frame.

A frame's declared `capabilities.isolation` is one of `kvm`, `microvm`, `container` or
`workstation`. A host document may also carry the optional `execution_hives` list of hive
prefixes the frame may execute; omit it for no restriction. Authoring routes are separate. Both
are accepted by the host-document schema so documents written by the plan-c build still load.

## Config and Beads readiness are separate

Use these names for different checks:

| State | Meaning |
|---|---|
| `CONFIG_READY` | The selected backend returned the expected committed config revision and canonical HQ identity. |
| `BEADS_READY` | The selected Beads engine reports an existing usable store or a supported recoverable origin, and bootstrap/readback succeeds. |
| `AUTHORITY_READY` | Current signed runtime authority and policy projection verify, and the frame's liveness evidence is present: **session and evidence rows** on a data-switched `dolt-server` frame (0.23.0), otherwise the trusted observer's receipts (0.22.x signed or receiver mode, and `git` HQ). |
| `ADMITTED` | An operator has admitted this declared frame under the current protected authority. |
| `ELIGIBLE` | All current frame, heartbeat, release, capability, hive-policy and dispatch predicates pass for the requested hive. |

`bh host provision --dry-run` reports engine/origin readiness; provisioning
reuses a supported store or hydrates it from a published origin. It does not
reinitialize an existing Beads database. A host can be `CONFIG_READY` while
`BEADS_READY` or `AUTHORITY_READY` is false. Neither config selection nor
successful hydration admits a frame. SQL outage or a changed authority revision
denies new intake instead of using Git or stale cached authority.

## Frame lifecycle and eligibility

Protected desired lifecycle states are `pending`, `active`, `draining`,
`drained`, `parked`, `quarantined`, and `retired`. `cordoned` is a separate
protected flag. The operator controls admission and lifecycle transitions;
the frame reports observations but cannot grant itself admission.

```mermaid
stateDiagram-v2
    [*] --> pending
    pending --> active: admit after trusted evidence
    active --> active: cordon (cordoned=true)
    active --> draining: drain with future deadline
    draining --> drained: trusted heartbeat reports drained
    drained --> parked: park
    parked --> active: resume (clears cordon)
    pending --> quarantined: quarantine
    active --> quarantined: quarantine
    draining --> quarantined: quarantine
    drained --> quarantined: quarantine
    parked --> quarantined: quarantine
    pending --> retired: frame-retire
    active --> retired: frame-retire
    draining --> retired: frame-retire
    drained --> retired: frame-retire
    parked --> retired: frame-retire
    quarantined --> retired: frame-retire
```

The CLI uses plan/apply/check with an expected protected revision. For example,
plan an admission without writing, then apply only the reviewed revision and
identity:

```sh
bh host admit plan frame-builder-01
bh host admit apply frame-builder-01 \
  --expected-revision <authority-revision> \
  --expected-host-id <host-incarnation> \
  --expected-release <running-release-digest> \
  --operator-key <approved-operator-key> --confirm
bh host admit check frame-builder-01
```

`admit` accepts a pending candidate only after current trusted registration and
at least three consecutive fresh accepted heartbeats; a second active
incarnation needs explicit `--supersede`. The other lifecycle verbs are:

| Verb | Effect and example plan |
|---|---|
| `cordon` | Stop new intake for an active frame: `bh host cordon plan frame-builder-01`. |
| `drain` | Request a bounded drain with a future Unix deadline: `bh host drain plan frame-builder-01 --deadline <unix-seconds>`. |
| `park` | Park a drained frame: `bh host park plan frame-builder-01`. |
| `resume` | Resume a parked frame and clear its cordon: `bh host resume plan frame-builder-01`. |
| `quarantine` | Deny intake pending operator recovery: `bh host quarantine plan frame-builder-01`. |
| `frame-retire` | Retire the declared frame/incarnation: `bh host frame-retire plan frame-builder-01`. |

Apply a reviewed plan with that verb's `apply` action, `--expected-revision`,
`--expected-host-id`, `--expected-release`, `--operator-key` when required,
and `--confirm`; use `check` to read back protected state. `drain apply` also
requires `--deadline`. `frame-retire` is frame lifecycle retirement; `bh host
retire` is the separate host-local decommission workflow.

`--expected-release` is the digest of the release the frame runs: the `release` a plan or
check prints, read from its latest verified heartbeat. The registration's release
(`registration_release` in the same output) is what the frame ran when it registered and is
never refreshed, so it is shown for information only; a mismatch refusal prints both the
expected and the running value (`bh-4y946b`). `bh host emergency-admit` likewise binds the
running release to the grant's and keeps every identity check (frame, host, instance,
beadyard, signing key, epoch). hq-service has no emergency-admission route yet, so on an
`hq.route: api` host `emergency-admit` and `emergency-revoke` refuse and name the explicit
opt-in: run that one command as `BH_HQ_ROUTE=sql bh host emergency-admit ...
--operator-settings <file>` against the protected SQL authority writer.

**Session-row frames** (`bh-r70zoy`). A data-switched SQL frame (`bh-owqdg`) is live by its
server-stamped session row and has no signed heartbeat receipts. On the SQL authority writer,
`emergency-admit` then judges that row: the plan prints `liveness_carrier: session`, the
session's stamps and ages, and as `release` the release its evidence row measured. Each
identity field a receipt binds has a session-row equivalent: frame, holder, instance, signing
key and epoch come from the committed registry route that owns the session table, read at the
grant's own authority head (which stands in for the receipt's audience); the session and
evidence rows must name the grant's epoch; the beadyard comes from the signed registration;
the config revision must be one the committed hive policies at that head bind. The session
row must be fresh by the HQ server's clock and committed TTL (on this carrier freshness is
checked, not waived), and the evidence row measured and current. A stale or foreign session,
another epoch, another config revision, an unmeasured release or a downgrade is refused, and
the refusal names the field. Conformance stays waived, and the 1800 s lifetime cap holds.

**Writer placements stay on the incarnation** (`bh-7e01c`). A hive's writer placement (its HQ
host lease) names a `host_id`, so a frame that joins with a new incarnation, for example on a
route cut-over, leaves every placement on the old one. Neither the join nor the retirement
moves or releases a placement: only the new holder's own two-phase adopt does. Both say so
instead of staying silent:

- `bh hq authority join` (and the join inside `bh host init` / `bh hq push`) reports each hive
  whose placement still names an earlier incarnation of the same frame, under
  `writer_placements` in its JSON and as a `⚠` line on stderr, with the command that carries it
  over: `bh host lease adopt <hive>` on the new incarnation once the old one is retired or
  quarantined (no `--force` needed), or the retirement to run first.
- `bh host frame-retire plan|check|apply` warns when the incarnation it retires still holds a
  placement, names each hive and the adopt to run on its new holder, and adds
  `writer_placements` to the plan and check JSON. The retirement is not refused: retiring is
  what lets the new holder adopt the placement without `--force`. A placement that could not be
  read is named too; a read failure never blocks the retirement.

An observation is not an admission. The sender publishes a signed bounded
heartbeat, for example `bh host heartbeat /run/beadhive/heartbeat.json`. Its
record binds frame ID, canonical HQ ID (v2), host incarnation, substrate
instance, key fingerprint, frame epoch, audience, config revision, monotonic
sequence, sender time, interval/TTL, release, state, conformance, capacity and
report digest. The trusted observer supplies current authority and durable
first-seen/replay receipts; sender-provided timestamps cannot make an old beat
fresh. TTL is exclusive (`age < leaseDurationSeconds`), capped at 900 seconds
and at least three report intervals. A repeated signed record does not renew
freshness.

### Host roles

A host's manifest (`hosts/<host_id>.yaml`) declares what it may do as a set of **roles**, each a
bundle of capabilities ([trust profiles ADR section 1](design/hq-trust-profiles-and-capabilities-adr.md#1-capabilities-and-composable-roles),
`bh-t1xwp`). `host.role` names one role; `host.roles` lists several. A manifest with only
`host.role` reads as the one-element set, so moving from `host.role` to `host.roles` needs no
migration: existing manifests serialise exactly as before (no `roles` key, no grant list).

| Role | Capabilities | Placement tenure (`failover_after`) |
|---|---|---|
| `viewer` | none (read only) | never placed |
| `planner` | `author` | never placed |
| `operator` | `author`, `admin` | never placed |
| `transient` | `author`, `claim`, `execute`, `publish` | 30 min |
| `executor` | `author`, `claim`, `execute`, `publish`, `place` | 60 min, floor 45 min |
| `director` | `place`, `admin` | never placed |

Record a set with a comma-separated `--role`, for example the attended workstation that authors
everywhere, administers HQ and executes the hives placed on it (`bh-ld32r`):

```sh
bh host init --role operator,executor --force
```

```yaml
role: executor          # the set's highest-tenure role, kept for single-role readers
roles: [operator, executor]
```

- **Union, then ceiling.** The host's effective capabilities are the union of its bundles;
  `viewer` adds nothing to a set. The fleet trust profile's capability ceiling then removes
  capabilities from every host regardless of its roles. Under `open` and `trusted` the ceiling
  removes nothing; under `verified` (the default) and `attested` it removes `admin` and `place`
  from every host without the operator binding (`$BH_HQ_OPERATOR_SETTINGS`), so placement goes
  through the director CAS ([HQ trust profiles](HQ.md#trust-profiles)).
- **Tenure follows the highest-tenure role.** A set containing `executor` uses the executor
  `failover_after` row and lease TTL, else `transient`'s. The `hq_live_failover_policy` rows keep
  their `executor` / `transient` scope. A set of never-placed roles is never placed, and
  `bh host lease adopt` refuses on it.
- **Admission approves the set.** A set that is not one legacy role (`executor`, `transient`,
  `viewer`) projects its capability list into the frame's `capabilities.grants`, so the
  admission grant records exactly the capabilities the host may exercise and
  `capabilities_match_admission` compares them. A frame that re-declares a wider set than it was
  admitted with fails closed until an operator admits the new set. `grants` is always derived
  from the roles; a hand-written list that disagrees is refused.
- **The role predicate is set membership.** Each write verb's `executor_role` predicate asks
  whether its one capability is in the effective set, so a `planner` authors but cannot claim,
  and full intake (the top-level `eligible` bit) asks for `execute`.

### Session and evidence rows (0.23.0, `dolt-server` HQ)

On `dolt-server` HQ the signed beat is replaced, per frame incarnation, by two operator-provisioned
single-row tables, `frame_<principal>_<epoch>_session` and `_evidence`
([HQ](HQ.md#session-rows), ADR §5, `src/beadhive/hq_sql_session.py`). The HQ server stamps both
times (`UTC_TIMESTAMP(6)`), so a frame's clock cannot make a stale frame look fresh and there is
no observer receipt to wait for.

- **Renewal** is its own loop, separate from conformance: one `UPDATE` per tick of the session
  row (`python -m beadhive.heartbeat_sender renew`, unit `beadhive-session-renew`, 60 s). The
  conformance job writes the evidence row on its own timer (default 300 s).
- **Expiry** is computed by the reader from the operator's `hq_liveness_policy`:
  `session_ttl_s` (default 300) for the session, `evidence_ttl_s` (default 900) added to the
  evidence's `measured_at`.
- **Data is the switch.** The reader uses these rows exactly when both tables exist for the
  incarnation, with no config key; otherwise it reads the signed inbox. During the Φ3 soak the
  sender dual-writes both.
- **`BH_FRAME_HEARTBEAT` is ignored** on a switched frame (logged as
  `ignored: session liveness`): a stale session is not waivable.
- **Claim-time stamps.** A claim records the admitted session `renewed_at`, evidence
  `measured_at` and evidence digest, replacing the receiver's per-beat audit.
- **Account hardening** is mandatory: frame accounts are `'<principal>'@'<frame address>'`,
  `REQUIRE SSL`, and no hive database is co-hosted on the HQ server.
- `git` HQ keeps the signed `HeartbeatLease`. Execution frames are scoped to `dolt-server` HQ.

**Release ranges (`bh-vfrem`, 0.29.0).** A SQL frame grant can carry an optional
`desired.release_policy` (`format`, a canonical PEP 440 `spec`, `catalog`). Without it the grant
is an exact pin and `release_matches` compares against `desired.release` exactly, as in 0.23.0.
With it, `release_matches` is `release_policy.admits`: the evidence epoch is current, the measured
digest has an **active** row in the signed release catalog, the row's version equals the reported
release id, and the version satisfies the spec. Both carriers (the session statement and the
signed beat) judge it, and the frame's own `heartbeat_report` refuses only outside the policy.
The grant's `release` becomes the policy's reference release, which the committed host manifest
keeps. `conformance_pass` is unchanged. Consequences:

- An in-range upgrade is an install and a daemon restart. No epoch advance, new principal or
  operator key. Frames may run mixed in-range patches.
- An out-of-range upgrade, a profile change, an emergency admission and every Git-HQ frame still
  use the exact pin and the reviewed rotation (`bh host release-upgrade`).
- `admit` still pins registration and first beat to the grant's reference release, so an
  already-upgraded in-range host is admitted or re-provisioned on the reference release, or the
  reference is re-planned.
- A policy can only be set once **every** frame reads 0.29.0 or later
  (`MIN_RELEASE_POLICY_READER`); readers on older releases cannot parse the grant.
- Waived mode (`BH_HQ_AUTHORITY_ENFORCE=false`) drops the policy conjunct as it drops the pin.

Operator steps (range, catalog provisioning and import, revocation, rollback and the factory
dogfood) are in the [release-range runbook](design/frame-release-upgrade-runbook.md#release-ranges-in-range-upgrades-without-rotation);
the design is [frame-release-range-adr.md](design/frame-release-range-adr.md). The version ranges
that existed in 0.23.0 belong to the test canary, not to grants
([CONFIGURATION](CONFIGURATION.md#fence-canary-ranges)).

Inspect a candidate and a hive's policy with:

```sh
bh host eligible frame-builder-01 --hive github/acme/api
```

Eligibility requires available current authority; declared active and
uncordoned lifecycle; exact frame/host/instance/HQ identity binding; a verified
fresh non-candidate heartbeat; matching release and capabilities; conformant
checks; compatible hive requirements; a role set that holds `execute`; positive
session capacity; and enabled dispatch. A false predicate denies intake.
`bh host eligible` explains predicates; it does not admit the frame. Claims
recheck eligibility at the write boundary. Each write verb consults only the
predicates of the one capability it asks for, so authoring needs identity,
admission and an uncordoned frame but not a fresh heartbeat, a matching release,
conformance, capacity or enabled dispatch. Claiming needs the same only under the
`open` and `trusted` trust profiles; with no profile, and under `verified` and
`attested`, a claim checks every predicate. `bh host eligible` reports the
decision per capability. See the
[eligibility contract](design/frame-eligibility.md) for the complete predicate
and lease rules.

`cordon` and `drain` stop new intake. Drain does not erase or steal an
incumbent hive lease: ordinary renewal/release remains bound to the current
authority, original compare-and-swap and expiry policy. Preserve the same host,
frame, actor, key, branches and leases across config cutover; do not reset or
re-enroll an incumbent as a migration shortcut.

### Ask before switching: `bh host release-check`

A grant that does not admit a new release lets every build, copy and switch step pass and then
refuses each beat, so the frame's session lapses. Ask first, on the frame, with the `bh` that is
running now:

```sh
bh host release-check <version|digest> [--digest sha256:…] [--json]
```

**Switch only on exit 0.** It reads this frame's verified authority and applies the beat's own
rules, the same functions `heartbeat_report.generate` calls: this host is the grant's holder,
the release passes (exact digest pin, or `release_policy` plus an active release-catalog row `AS
OF` the verified head), and the committed host manifest matches the grant and names a release the
grant admits. The installed release is never consulted.

Best is to judge the exact artifact. Build the new environment, measure it with its own
interpreter, then ask with both halves:

```sh
<new-env>/bin/python -c 'from beadhive.release_measurement import installed_release as m; print(m())'
bh host release-check 0.41.1 --digest sha256:<measured>
```

(`scripts/release-manifest.py` computes the same digest from a wheel.)

| What you pass | Exact pin | `release_policy` |
|---|---|---|
| `VERSION --digest D` | the digest decides; the version is not part of the rule (`id_checked: false`) | that exact pair is judged |
| `D` alone | judged | the version is taken from the catalog; refused `ambiguous_digest` if several versions hold `D` |
| `VERSION` alone | refused `digest_required`, even for the grant's own reference version | the catalog's active digest for the version is judged and reported; compare it with what you will install |

A version must be written as an install reports it (`0.41.1`, not `v0.41.1`); a digest is
`sha256:` and 64 lowercase hex digits.

| Exit | `outcome` | `reason` values |
|---|---|---|
| 0 | `admitted` | `admitted` |
| 1 | `refused`: the grant was read and would not admit it here | `pin_mismatch`, `digest_required`, `release_not_catalogued`, `outside_release_policy`, `ambiguous_digest`, `identity_mismatch`, `manifest_unavailable`, `manifest_mismatch`, `no_current_grant`, `unprovisioned_principal`, `grant_retired` |
| 2 | (CLI usage error, no payload) | a malformed argument |
| 3 | `undetermined`: something could not be read or verified | `configuration_unavailable`, `unsupported_hq`, `authority_unavailable`, `authority_unverified`, `authority_refused`, `unknown_catalog`, `unsupported_policy`, `catalog_unavailable`, `manifest_unreadable`, `check_failed` |

`--json` prints one document with every key always present (`schema_version` 1, `command`
`host release-check`):

| Key | Value |
|---|---|
| `admitted`, `outcome`, `reason`, `detail` | the verdict; `detail` is fixed bh text, never transport or config error text |
| `release` | `{requested, id, digest, id_checked}`: what you passed and what was judged; unknown halves are `null` |
| `route` | `sql`, `api` or `null` (configuration unreadable) |
| `authority` | `{head, mode}` (`mode`: `signed` or `trusted`), or `null` if none was read |
| `grant` | `{frame_id, epoch, state, basis, release, release_policy}` (`basis`: `pin` or `release_policy`), or `null` |
| `catalog_row` | the row that judged the asked release (`{catalog, version, measured_digest, status, algorithm, active_digests}`), or `null` |
| `not_proven` | the limits below, as strings |

**Routes.** Both `hq.route: sql` (this host's SQL frame runtime) and `hq.route: api`
(hq-service). On `api` it uses only `GET /authority`, `GET /eligibility/{frame}`, `GET /config`
and `GET /release-catalog/{catalog}` (with a measured release for the verdict row, without one to
complete a lone version or digest). It never reads `/hive-leases`. As for the beat on this route,
the client verifies the authority signature (in `signed` mode) and restore floor, authority
expiry is hq-service's check, and the catalog row is as hq-service serves it. A Git HQ host has
no such admission to ask about and gets `unsupported_hq`.

**No writes.** It sends no beat, session renewal, evidence or HQ write. Like every verified
authority read, it may advance this host's local restore floor and learned fleet authority mode.

**`admitted` does not prove:**

- that the grant, committed manifest or catalog stay as read until the switch and the next beat;
- that the switched install measures that digest and reports that version (nothing is built or
  measured here);
- that the *target* release applies the same rule: the running `bh` judges. A downgrade to a
  release older than `release_policy` support would apply an exact pin instead;
- the rest of the beat: hive readiness and other conformance checks, session capacity, the
  signing key, session renewal, transport and the receiver's or hq-service's acceptance;
- the catalog row's Sigstore provenance, which is not re-verified here;
- in `trusted` mode, the authority's signature or expiry.

`BH_HQ_AUTHORITY_ENFORCE=false` waives eligibility predicates, not the beat's release rule, so
the verb still applies the rule.

## Add another machine

Git compatibility mode uses the Git HQ remote and its explicit clone path.
Central SQL mode attaches from HOST-local trust metadata and broker references;
it does not require an HQ checkout or HQ GitHub credential. Both modes still
need ordinary source-repository provider access. Use `bh host provision
--dry-run` to inspect readiness before applying. A real SQL selection requires
the reviewed seed/readback and guarded HOST selector switch in the
[cutover runbook](design/dolt-hq-config-migration-runbook.md); this guide does
not assert that deployment occurred.

The homelab walkthrough is one historical reference design, not a platform
requirement or deployment proof. Until a published release contains these APIs, install only an
approved exact Fleet source revision with its matching managed-check closure receipts; do not use
floating `latest` or assume version `0.20.2` contains them. The receipts qualify source checks,
not a built artifact. The final deployment handoff must name the exact artifact hash and Nix store
closure for that source revision. The homelab reference is: [homelab revision-5 provisioning example](https://github.com/briancripe/homelab/blob/main/docs/wip-bead-frame-provisioning-design.md),
linked from the [Frame platform design](https://github.com/beadhive/frame/blob/main/docs/design/frame-platform.md).

## Switch back to Git after SQL edits

Do not switch by setting `hq.sql.enabled: false` or pointing at the old checkout.
Freeze central config publishers, prove the bounded writer-suspension evidence,
export and sign the latest SQL config and the same `beadyard_id`, verify parity
and lineage, install/read back the Git mirror, then use the guarded HOST selector
procedure. Keep SQL history and the original private journals. The exact
commands and recovery behavior are in the
[latest-authority rollback procedure](design/dolt-hq-config-migration-runbook.md#latest-authority-return-to-git).

After verified live cutover, the old Git checkout can be described as a
historical config snapshot and automatic config publication must have stopped.
That does not retire HQ: HQ-origin beads, intake/escalations, signer custody,
backups, replication, credentials and remote recovery each need an independent
durable path and successful restore. See the
[deprecation readiness assessment](design/hq-config-deprecation-readiness.md).

## Source and acceptance evidence

The [Dolt-first cutover ADR](design/dolt-first-hq-config-cutover-adr.md) records
the decision boundary. The [current seed inventory](design/dolt-hq-current-seed-inventory.md)
and [redacted seed evidence](design/dolt-hq-seed-evidence.md) identify source
ownership without publishing config values. The [composed membership E2E record](design/fleet-membership-e2e-evidence.md)
and [readiness assessment](design/hq-config-deprecation-readiness.md) report
isolated source-backed proof and its limits. These records do not establish a
live central endpoint, production HOST selector, stopped writer, deployment,
Beads migration or HQ retirement.
