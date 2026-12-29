# Factory HQ — the fleet's durable, authoritative store

**Optional. One machine needs no HQ.** This page is for running your own shared HQ, an advanced
operation: start it only if you mean to ("I'm setting up an HQ"). To join an HQ someone else
runs, read [JOIN-HQ.md](JOIN-HQ.md) instead. Beadhive's own HQ is private and is not for users.

**Factory HQ** is the fleet's authoritative home for HQ-origin Beads and HQ configuration
(module: `hq.py`). The cross-hive read aggregate is a separate, disposable per-host [hub](HUB.md)
built by `bh sync`. Fleet configuration uses explicit `hq.mode`: Git mode reads `fleet.yaml`;
`dolt-server` mode reads a committed shared SQL config snapshot. Selecting a config backend does
not move HQ's own Beads database. See [fleet membership and HQ modes](FRAME-FLEET-MEMBERSHIP.md)
and [CONFIGURATION](CONFIGURATION.md#hq-configuration-authority).

It is registered as a **singleton** (`kind=hq`) under the reserved synthetic identity
`local/factory/hq` — local infra like the hub/cache, never a git-workspace provider, never
a real repo you clone by hand.

## `bh escalate` without an HQ {#escalate-without-hq}

`bh escalate` files into an HQ, and it never suggests making one. On a machine that never had an
HQ it prints your message, says it was **not filed**, and exits **1**. That is not something to
repair: carry on, and tell the person or agent who gave you the work. Inside a registered hive it
also prints the `bh report` command that files the message there as untriaged intake; run it if
you want it kept. Control characters in the message are written out (`\x1b`), so the printed
command is safe to paste.

A host that has or had an HQ (an `hq` setting, a registered entry, the HQ folder or its backups)
is at fault instead: `bh escalate` prints the recovery command, also exiting **1**. On a terminal,
with the HQ folder still there, it offers to register it first.

## Where it lives

`~/.beadhive/hq/` (override `$BH_HQ`, legacy alias `$WS_HQ`) — the local Git HQ checkout and
`bd` store (embedded Dolt under `.beads/`, prefix `hq`). Fleet configuration can select this
Git carrier or a separate shared Dolt config service; that selection does not relocate the HQ
Beads store.

HQ holds only what originates in HQ. Cross-hive aggregation belongs to the [hub](HUB.md) and
always lands there (`bh sync`, read with `bh hub bd ready` / `bh hub intake`); `bh hq bd …` and
`bh hq intake` read HQ's own store. See [Hub vs HQ](#hub-vs-hq) — this reverses what bh-ohx2
recorded, deliberately.

## Repo layout

Local-only (no remote wired yet), HQ is just a `bd`-initialized store — `.beads/` and nothing
else. `bh hq init` scaffolds the distributable layout the first time it wires a remote:

```text
~/.beadhive/hq/
├── .beads/            # embedded Dolt — HQ-origin Beads
├── fleet.yaml         # Git-mode fleet config base (CONFIGURATION.md#fleet-host)
├── workspace.toml     # git-workspace providers — fleet truth (the clone PATH stays host-local)
└── hosts/
    └── README.md      # placeholder — per-host manifests land here as `<host_id>.yaml`.
                        # Schema + read/write/validate API: beadhive.hosts (bh-ytbb.3). No
                        # writer populates this directory yet — `bh host init` (bh-ytbb.5) is
                        # the CLI that will. Today the HOST side of the fleet/host split still
                        # lives in each host's own local ~/.beadhive/config.yaml.
```

In Git mode, `fleet.yaml` is written from the subset of the initializing
host's own resolved config that belongs to the fleet partition (`schema_version`,
`delimiter`, `orgs`, `dimensions`,
`exclude`, `managed_repos`, `work`, `passthrough` — see
[config_partition.py](../src/beadhive/config_partition.py)). `workspace.toml` copies that
host's own `workspace*.toml` when the git-workspace integration is enabled and resolvable,
else a placeholder a later host fills in.

## Naming pattern

An HQ has a remote only when you give it one. The usual name on GitHub is `<owner>/beadhive-hq`,
and `bh hq init --create` suggests `<your gh login>/beadhive-hq`. Set one with:

```sh
bh config set hq.remote <owner>/beadhive-hq
```

`hq.remote` is host-scoped config, so it is not itself carried inside `fleet.yaml`.

## `bh hq init` — initialize or attach HQ {#hq-init}

```sh
bh hq init             # Git mode: a local store, plus wire/push if hq.remote is set
bh hq init --create    # Git mode: also create the remote (private, empty), then wire and push
bh hq init --dry-run   # Git mode: preview the pre-push backup plan; SQL mode: inspect attachment
```

**First call in Git mode** (no `hq`-kind hive registered): `bd`-inits the store at
`~/.beadhive/hq` (prefix `hq`) and registers the synthetic `local/factory/hq` identity. It does
not aggregate the fleet. `bh sync` builds the disposable per-host hub. If SQL config is already
selected, `bh hq init` reports the committed central attachment and returns without wiring a
Git remote.

**With no `hq.remote` and no `--create`, that is all it does.** The HQ is local to this machine:
no `gh` call, no `git push`, no network. It says so, and how to add a remote on purpose.

**With `hq.remote` set or `--create` passed** (on the first call or any later one) it wires the
remote, which is itself idempotent:

- Already has a `git remote origin`? Prints its URL and no-ops.
- `--create` with no `hq.remote`: offers `<your gh login>/beadhive-hq` (taken without asking when
  there is no terminal or `--auto` is passed). No name to offer? Skips wiring with a hint.
- Otherwise: probes the remote (`git ls-remote --heads`) and refuses — **never force-pushes**
  — if it's unreachable or already carries content on `refs/heads/*`.
- Takes and verifies a **three-level pre-push backup** under `~/.beadhive/hq-backups/<date>/`
  before touching anything: a portable JSONL export (line count cross-checked against `bd
  status`'s reported issue count), a tarball of the local embedded-Dolt store, and — only when
  the remote already carries a pre-existing `refs/dolt/data` — a copy of it pushed to a
  `refs/backup/dolt-data-schema-<...>-bd-<...>-<date>` ref outside `refs/dolt/`, so it can
  never be clobbered by the push that follows. Refuses to push if any level fails to verify.
- Scaffolds `fleet.yaml`/`workspace.toml`/`hosts/` (only what's missing — idempotent),
  commits if anything changed, `git remote add origin` + `git push origin main`, then `bd dolt
  remote add origin` + push `refs/dolt/data`.

Re-running `bh hq init` once the Git remote is wired is a clean no-op.

### Git-mode fleet writes after init {#fleet-writes-after-init}

When `hq.mode: git` is selected and this host has a real `fleet.yaml`, `managed_repos` is
fleet-scoped truth. Hive registry changes update that Git-mode config source. This section does
not describe `hq.mode: dolt-server`, where the committed SQL snapshot is authoritative.

Git HQ config edits remain local until published. In Git mode, `bh hq push` commits dirty
tracked HQ config and publishes the Git and HQ Beads halves; it does not refresh the per-host
hub or switch config authority. SQL mode reads the selected committed snapshot and does not
publish central config. `bh sync` builds the per-host hub view separately:

```sh
bh hq push       # publish in Git mode; in SQL mode, publish HQ Beads only if a local store exists
bh sync          # rebuild the local cross-hive hub
```

For central SQL config setup, source review, initial seed and guarded switch, follow the
[migration runbook](design/dolt-hq-config-migration-runbook.md).

## `bh hq push` — publish HQ again, after `init` {#hq-push}

```sh
bh hq push             # Git mode: auto-commit tracked config changes, then publish Git and HQ Beads
bh hq push --dry-run   # preview only; no writes
bh hq status           # read-only status of available Git and HQ Beads observations
bh hq status --json    # versioned identity, location, availability, and freshness contract
```

`bh hq init`'s `engine.push_state` call is **one-shot** — it fires only the first time a remote
is wired; every later `bh hq init` hits the "remote already configured" no-op and pushes
nothing. Before `bh hq push` existed, keeping HQ current took three hand-run, hand-ordered
commands (`bh sync`, `git -C ~/.beadhive/hq push`, `cd ~/.beadhive/hq && bd dolt push`), with
nothing in the CLI surfacing that HQ had drifted from its remote at all (bh-z9hl).

`bh hq push` does not run `bh sync`; the derived cross-hive aggregate belongs to the hub and is
per-host. In Git mode it commits dirty tracked HQ config, then publishes `main` and HQ's own
Dolt Beads state when either has changes. In SQL mode it reads and reports the selected committed
config revision, then publishes only HQ-origin Beads state when a local HQ Beads store exists;
without a local store, that Beads action is a no-op. It does not publish central config. The only
preview option is `--dry-run`; `--no-sync` and `--git-only` are not supported.

`bh hq status` reports available Git, config and HQ Beads observations. `bh hq status --json`
emits the v1 machine contract documented by
[`docs/schemas/hq-status-v1.schema.json`](schemas/hq-status-v1.schema.json). Its canonical
`cwd` comes from Beadhive's own `BH_HQ` → `BH_HOME/hq` resolution. The projection distinguishes
available, authoritatively absent, and unavailable observations. Its retirement intent is
advisory: incomplete facts always say retain, and consumers still own proof that a target is
plugin-owned and locally safe to remove.
The command remains read-only in every state.

### Canonical HQ instance identity

`beadyard.json` carries one anonymous, canonical UUID4 named `beadyard_id`. It identifies the
HQ instance across its Git and Dolt config carriers, portable snapshots, and backups. It does
not authenticate an operator, replace a signing key, or identify a storage backend. A new HQ
generates it once during explicit setup; ordinary loads and config publications never mint or
replace it. Copying or migrating the same HQ preserves its ID. A separately created HQ gets a
different ID even when its human name, repository name, or database name matches.

`bh hq beadyard --json` inspects the selected Git or Dolt config backend. Its `legacy` state
means no identity has been published; `pending` means an explicit Git adoption has durable
local intent and may be retried against its **original** main revision; `incomplete` means Git
main carries an ID while protected fleet config still needs its matching v2 publication.
Unavailable authority returns an error rather than a guessed legacy state. The separate
identity view leaves the published `bh hq status --json` v1 shape unchanged.

On an `hq.route: api` host, inspection reads the hq-service config snapshot (`api` backend)
and never a local Git HQ; a malformed or duplicated identity document is an error. hq-service
has no adoption route, so the adoption steps below do not apply to the `api` backend.

Legacy adoption is an explicit operator operation. After recording the revision from
inspection, use `bh hq beadyard-adopt --expected-revision <original> --confirm`; protected
Git also requires `--operator-key <approved-ssh-private-key>`. Git adoption checks and signs
the original main parent, then publishes the same ID under the original protected config
revision and its immutable witness. A lost reply can be retried with the **same** original
revision against a durable, owner-held completion receipt. Recovery verifies the signed
first main child, its unchanged identity, and the first protected config witness, even if
ordinary main or config edits followed. A later unrelated writer does not silently become a
new adoption parent. Selected
Dolt config-only adoption uses the original committed config CAS and a durable publication
receipt without creating a Git or Beads HQ checkout. A copied foreign ID, missing intent,
changed original parent, or mismatch between local and committed IDs refuses.

Protected legacy authority grants remain recorded during adoption. New frame admission
stays denied until an operator explicitly runs `bh hq authority bind-beadyard
--expected-revision <authority-sha> --operator-key <approved-ssh-private-key> --confirm` and
the same frame signer publishes fresh, correctly bound registration and heartbeats for the
ordinary observer to accept. Binding preserves the frame, holder, instance, key, epoch,
receipt, grant expiry, epoch floors, and retired history; it cannot revive an expired grant.
Historical unbound heartbeats and hive leases do not qualify new intake. An existing holder
may renew or release its exact live lease under a signed v2 carrier, the original lease CAS,
current bound authority and config, and the established expiry/drain rules. No actor, branch,
signing key, or hive lease is automatically reset or retired by adoption.

For a protected Git server, the committed config change also fences the server's old
`hive_policies[*].config_head` projection. An operator must explicitly run
`bh hq beadyard-policy-refresh --expected-policy-digest <original-sha256>
--expected-config-head <original-config-sha-or-empty> --operator-anchor <operator-anchor>
--expected-config-parent <signed-v1-config-sha> --anchor <operator-anchor>
--anchor <each-frame-anchor>
--confirm` before a new bound lease renewal. The command requires the complete, explicitly
named protected anchor set. It verifies that the latest signed config commit added only this
HQ's identity to the original v1 config, then changes only the projected config head and each
anchor's matching policy digest. Generation, signer, executable/runtime bytes, projected hive
requirements, validity, and lease fields stay pinned. The broker's receive lock covers the
original-head check and the entire rotation. If interrupted, old and new anchor bytes may be
temporarily mixed; readers fail closed until the same operator retries the exact original
request against its durable intent. A completed rotation retains an operator-owned receipt;
the same original request can recover a lost final reply only while the signed config head
and all published policy/anchor bytes still match. Ordinary reads never refresh an anchor
automatically. A newer config head or foreign anchor bytes refuses recovery. This is an
operator filesystem custody operation on the server; it does not authenticate with a private
key, deploy, or contact
an external HQ. The separate adoption and authority-bind commits still require approved
operator signatures. A blank original policy projection is accepted only when the pinned
signed v1 config parent is its first publication and the v2 child contains only the identity
addition.

Both depend on `main` carrying upstream tracking, which `bh hq init`'s first push now sets
(`git push -u origin main`) — a bare `git push`/`git pull` in `~/.beadhive/hq`, and the
ahead/behind detection itself, both silently failed/hid drift without it.

The raw passthrough also works for the one-shot case: `bh hq bd dolt push` publishes the Dolt
half directly. It needs no special allowance any more — `bh hq bd …` goes to HQ's own store,
which is authoritative and takes ordinary writes. (The *hub* refuses `bd dolt push` outright:
it has no remote and is never published. See [HUB — the contract](HUB.md#contract).)

### What `bh hq bd` accepts {#hq-bd}

`bh hq bd` runs on the HQ store and no other. It refuses, naming the command to use instead:

- a flag that selects a store, anywhere before `--`: `-C` in every spelling (also inside bundled
  short flags), `--directory`, `--db`, `--database`, `--global`, `--repo`, the `--server-*`
  flags, and any other long flag whose name says it selects a store. The one exception is
  `gate create --type gh:pr|gh:run --repo owner/repo`. Text that starts with a dash is written
  as `--description=…`;
- `bd connect`, `init`, `dolt set`, `repo add`, `doctor` with a path, and `config set` or
  `set-many` of `dolt.*`, `routing.*` or `repos.*` (`dolt.auto-*` is allowed);
- a `bd sql` statement that could write elsewhere. Every statement is one statement, with no
  comment (`--`, `#`, `//` or `/*` outside quotes), and no backslash outside a backticked name
  except one that cannot escape a quote. A read
  may name any database. A write is `INSERT`, `UPDATE`, `DELETE` or `REPLACE` (or
  `CALL DOLT_ADD` / `DOLT_COMMIT`) with no dot outside a number or a string, so write
  columns without a table alias;
- `--hive` and `--all` after the command, as `bh bd` does.

The variables that pick a database or its files (`BEADS_DB`, `BD_DB`, `BD_DATABASE`,
`BD_GLOBAL`, `BEADS_DIR`, `BEADS_DOLT_SERVER_DATABASE`, `BEADS_DOLT_DATA_DIR`) are not passed to
bd. `routing.*` is fixed to HQ for the call (`BD_ROUTING_MODE` empty and `_DEFAULT`,
`_CONTRIBUTOR`, `_MAINTAINER` set to `.`), whatever a config file says. The command says so when
one of these variables was set. The server address and mode variables
(`BEADS_DOLT_SERVER_HOST`, `_PORT`, `_SOCKET`, `_USER`, `_TLS`, `_MODE`, `BEADS_DOLT_PORT`,
`BD_DOLT_HOST`, `BEADS_DOLT_SHARED_SERVER`, `BEADS_SHARED_SERVER_DIR`) are passed on: a host may
reach its own HQ server through them. Because they are honoured, a second server holding a clone
with the same project id would receive the write.

A write also needs this frame's own eligibility for the capability `bh bd` would ask: a frame
that is not admitted, or is cordoned, quarantined, retired or revoked, is refused. When HQ cannot
be reached the [trust profile](#trust-profiles) decides; any other failure of the check refuses.
Only these count as unreachable: a refused, timed-out or unroutable TCP connection; a name that
does not resolve, or whose lookup times out; and, on the SQL route, a server that accepts the
connection and sends no greeting before the timeout. A failed credential or login, a TLS error
(including a TLS handshake that gets no answer), a server that closes instead of greeting, and a
reply lost or late after the greeting all refuse. A greeting that starts and never completes
before the timeout counts as no greeting. A tunnel or proxy that accepts and closes while HQ is
down therefore gives a refusal, not an outage. So does a `502`, `503` or `504` from
hq-service, which is an answer and not an outage.
No host lease is asked for, because the HQ store has no primary. A host that is no frame may
write. Reads, and filing a new top-level bead, are not checked.

For a hive, use `bh --hive <hive> bd …`. `bh hq intake` is not affected.

## `bh hq clone` — bootstrap a second host {#hq-clone}

```sh
bh hq clone
```

For a host with **no local HQ at all**: refuses (never clobbers) if `~/.beadhive/hq` already
exists. It takes the address from `hq.remote` only. Unset, a terminal is asked for it; without one the
command refuses before contacting anything. No address is ever derived from your `gh` login or
your workspace. An empty `~/.beadhive/hq` folder is used.
Clones `main` (`fleet.yaml`/`workspace.toml`/`hosts/`), hydrates bead state from
`refs/dolt/data` via `bd bootstrap` — the same seam the hub uses to hydrate an uncloned hive —
then registers the `local/factory/hq` synthetic identity so `bh hq bd ready` resolves to it
afterward.

## Hub vs HQ — two stores, two jobs {#hub-vs-hq}

**Settled by bh-89wxf: they are DIFFERENT STORES.** This supersedes bh-ohx2, which recorded the
opposite — that `bh hq bd …` and `bh hub bd …` were one code path hitting one store. That was
accurate when it was written and is no longer true.

| | [hub](HUB.md) — `~/.beadhive/hub/` | HQ — `~/.beadhive/hq/` |
|---|---|---|
| What it holds | every hive's beads, hydrated | HQ-origin `hq-` prefixed beads; Git-mode config files may also live here |
| Where truth lives | in each hive | HQ Beads here; fleet config in the selected Git or SQL backend |
| Remote | none, ever | Git mode: `hq.remote` for Git and `refs/dolt/data`; SQL config has its own endpoint |
| Rebuildable | yes — `rm -rf` + `bh sync` | no; it is the original |
| Issues ids | **no** | yes (`hq-…`) |
| Refreshed by | `bh sync` | HQ Beads are authored; central config is published through its selected backend |
| Read with | `bh hub bd …` | `bh hq bd …` |

**Why they had to split.** The historical rows described below are migration context; current HQ
contains HQ-origin beads, while each host builds its own derived hub. bd's sync-concepts and
bucket-federation guides give one rule:
**one database per remote path**, and "one path, multiple databases" is named there as creating
irreconcilable divergence. HQ's path was carrying two — HQ's authoritative beads, and a
per-host derived aggregate that *every* host rebuilt wholesale and pushed. Since every mutation
touches `updated_at`, the guide warns that even disjoint edits to one issue between syncs
conflict; a per-host wholesale rebuild inside a replicated database is the maximal-conflict
shape available. And `bh hq clone` supports a second host explicitly, so this was designed for,
not hypothetical.

So each half went to the side of the line bd already draws:

- **HYDRATION** (`bd repo add` / `bd repo sync`, reading derived JSONL, N databases one-way
  into one) → the hub. Derived, per-host, rebuildable, never pushed.
- **DOLT REPLICATION** (`bd dolt push`, one database, many hosts) → HQ. Authoritative,
  exactly one database on its path.

`bh hq push` does not refresh the hub. In Git mode it publishes HQ's Git and Beads halves; in
SQL mode it reports the central config revision and publishes HQ-origin Beads only when a local
HQ store exists. The `--no-sync` and `--git-only` flags are gone.

### `intake` — the naming, said out loud {#intake-naming}

`bh hq intake` used to be the director's **fleet-wide** inbox: a cross-hive read wearing HQ's
name. One verb was carrying two scopes silently. The verb keeps its meaning — "untriaged
inbox"; the **surface names the scope**:

```sh
bh hub intake        # fleet-wide, every hive — the director's inbox (was `bh hq intake`)
bh hq intake         # HQ's OWN escalations, filed by `bh escalate`
```

`bh hq intake` prints a pointer to the fleet-wide one, so the rename does not strand anybody
mid-habit.

### Migrating a host whose HQ already carries the aggregate {#prune-aggregate}

No Dolt surgery, and nothing to hand-edit. Two halves:

- **The hub half needs nothing.** It is derived: `bh sync` builds it. (A pre-existing
  `hub`-prefixed hub is moved aside and rebuilt automatically — see
  [HUB — Migrating an existing host](HUB.md#contract).)
- **The HQ half** drops the rows that were never HQ's:

```sh
bh hq prune-aggregate              # dry run: which beads, and where the copy goes
bh hq prune-aggregate --confirm    # bd delete them, then re-assert HQ is clean
bh hq push                         # publish the now-single-purpose database
```

`bd delete` is an ordinary bd mutation, so it replicates through `refs/dolt/data` like any
other — a second host picks the cleanup up on its next pull instead of each host repairing its
own copy. The alternative (export the `hq-` beads, re-init, re-import) was rejected: it
discards HQ's Dolt lineage and leaves every other host's clone diverged from a store it can no
longer fast-forward to.

Every pruned bead is meant to be a derived copy of a bead that still lives in its own hive, and
`bh sync` puts the cross-hive view back in the hub where it belongs. An edit made only on HQ's
copy is not in the hive, so `--confirm` first writes what it deletes (and the HQ beads whose
links or text the delete rewrites) to `$BH_HOME/backups/hq/pruned-<instant>-<id>.jsonl`, mode
0600, and prints the `bd import --allow-stale` that puts them back. Run later, that import
overwrites any newer edit to the beads in the file. If the copy fails, nothing is deleted. No
retention removes the file.

`bh hq restore` of a Dolt-native backup overwrites the live store in place, so it first takes a
pre-restore snapshot of that store under `$BH_HOME/backups/migrate/local/factory/hq/`, as
`bh backup restore` does, and prints the command that brings it back: `bh backup restore <set>
--hq`, or, where the restored store is another project than the one replaced (a re-made HQ
restored from the old one's backup, which `bh backup restore` refuses), `bd backup restore
<set>/dolt-native --force` in the HQ directory. Neither `hq restore` nor the `bd` command
keeps the replaced store's registered remotes. The migrate root's retention
(`backup.migrate_keep`) can later remove the set.

If the snapshot fails, nothing is overwritten. Where something is writing to HQ, stop it and run
the restore again. Where HQ's store does not open, see the next section.

### Rebuild an HQ that does not open

**Do not rebuild a healthy HQ.** Read the reason `bh hq restore` printed and go down this list.
The server log is `dolt-server.log` in the shared server directory (`$BEADS_SHARED_SERVER_DIR`,
else `~/.beads/shared-server`).

- **Login or password.** The reason says `Access denied`. Fix the credentials this host gives the
  server.
- **bd version or schema.** The reason names a `schema` or a version. Run `bd version` and use the
  bd that last wrote HQ ([UPGRADING.md](UPGRADING.md)).
- **A lock.** The server does not start and its log says `is locked by another dolt process`. Stop
  that process. This is not damage, although the reason `bh` prints does not mention a lock.
- **Server down or not answering.** `bd dolt status` says it is not reachable. Start it
  (`bd dolt start`, or your service manager) and try again. If it does not start, read the log:
  rebuild only if it reports HQ's database as damaged (`corrupt manifest`, or other corrupt,
  missing or unreadable files), not as locked.
- **Wrong port or another server.** The reason says `database "hq" not found on Dolt server at`
  an address, or (bd 1.3.4) only hints at `bd init`. Run `bd dolt status` in the HQ directory and
  compare its host and port with your Dolt server's. If they differ, point `bd` at your server. A
  damaged store gives the same words, so if they match, this item does not explain it.
- **A hint to run `bd init`** (bd 1.3.4 can print `Use bd init only when creating a brand-new
  project`). Do not run `bd init` for this. Go through the items above.

Rebuild only after you have ruled out every item above, and then only if one of these is also
true: your own server (the same host and port) answers and HQ still does not open, or it will not
start and its log reports HQ's database as damaged.

**What a rebuild loses:** HQ goes back to the backup. Beads and edits made after it stay only in
the folders you move aside in step 2.

You need the backup set, the directory under `$BH_HOME/backups/hq/`. Check that it holds
`issues.jsonl` before you move anything. `bd backup restore --force` cannot open a damaged store,
and `bh hq init` does nothing for a registered HQ.

1. Stop the Dolt server. Every hive on it is unavailable until step 3. One bd started:
   `bd dolt stop` in a hive directory or in HQ's. One run by a service: stop it with its manager.
   Run no other `bh` or `bd` command before step 3, because bd may start the server again.
2. Move both folders aside (do not delete them):
   - `.beads/` in the HQ directory (`$BH_HOME/hq/`);
   - HQ's database in the server's data directory: `$BEADS_SHARED_SERVER_DIR/dolt/hq`, and
     `~/.beads/shared-server/dolt/hq` when that variable is not set.
3. If a service runs the server, start it. Otherwise the next command starts it.
   `bh hq restore --from <set> --level jsonl --confirm` makes a new HQ store.
4. `bh hq restore --from <set> --confirm` restores the full backup over it.

## Authority modes {#authority-modes}

Since 0.24.0 (`bh-taa04`) HQ authority runs in one of two modes. The mode decides whether
operator publications are signed and whether the authority expires. The modes are the first
column of the fleet's [trust profile](#trust-profiles): `open` and `trusted` run `trusted`, and
`verified` (the default) and `attested` run `signed`.

| | `signed` (default) | `trusted` (opt-in) |
|---|---|---|
| Operator key | Needed for every authority and fleet-config change | Needed once, to raise the fleet |
| Authority expiry | None by default (a far-future sentinel); `--duration` opts in | None; not enforced even when set |
| Frames check | Operator signature, config binding, cordon, admission | Content only; no signature, expiry or head binding |
| Cordon, retire | Immediate | Immediate |
| Joining a frame | Operator grants and enrolls it | Open: any frame that can register |
| Anyone with HQ write access | Cannot change authority | Is effectively admin |

**Which mode should I use?**

| If your fleet is... | Use |
|---|---|
| One operator, a factory you fully control, no operator key at hand most of the time | `trusted` |
| Several people or hosts with HQ write access, or HQ reachable by anything you do not control | `signed` |
| Not sure | `signed` (the default; nothing to do) |

### The two modes and their trust deltas

**`signed` (default).** Operator publications carry an operator signature and frames verify it.
The authority no longer expires by default: it is signed with a finite far-future sentinel,
`expires_at` 4102444800 (2100-01-01Z), so there is no dead-man switch and no renewal chore.
Revocation is unchanged and immediate: cordon, retire and emergency actions are operator-signed
republications that frames see at once. What you give up is automatic lapse. A stolen or
forgotten authority does not time out; only an operator action ends it. Pass `--duration` (below)
to opt back into a finite expiry.

**`trusted` (opt-in).** Authority, fleet config, lifecycle and the heartbeat are accepted without
signature, expiry or head binding, and the operator publishes them without the key. Content is
still honored: cordon, admission state, release pins and caps still apply. The trust delta:
**HQ write access is admin**, and in a trusted fleet anything that can reach HQ with write access
and register can join (open admission, below). The operator key stays off the frame in both
modes; trusted simply stops needing it for routine work.

### Which mode a frame uses

A frame's effective mode resolves, first match wins:

1. `BH_HQ_AUTHORITY_MODE` (env): `signed`, `trusted` or `inherit`.
2. Deprecated `BH_HQ_AUTHORITY_ENFORCE=false` ([below](#unsupported-disabling-hq-authority-enforcement)).
3. Frame-local `hq.authority_mode` in `host.yaml` (or the `hq` section of the operator settings
   file): `signed`, `trusted` or `inherit` (default). HOST-only; never a fleet key.
4. `inherit` follows the **fleet default** `hq.default_authority_mode`, else `signed`.

An invalid value fails closed to `signed` with an error. With nothing configured every frame is
`signed`. A `trusted` frame is a frame-local waiver (doctor reports one WARN); the fleet default
is how a whole fleet moves.

### Unsigned records

Key-less trusted publication writes an explicit marker that only a trusted frame accepts; a
signed frame rejects it, fail closed, with a message naming both fixes.

- SQL HQ: the `operator_signature` column holds the ASCII bytes `unsigned:trusted` instead of a
  signature.
- Git HQ: an ordinary commit with no `gpgsig` header whose message ends with the trailer
  `Bh-Authority-Signature: unsigned (trusted)`.

The payload is byte-identical to a signed publication; only the signature is absent. Trusted
frames also accept signed records. **Existing Git HQ server hooks need re-provisioning by a
trusted operator** before they accept unsigned pushes (a local-only Git HQ is unaffected).

### No expiry by default, `--duration` opt-in {#authority-expiry}

`bh hq authority rebind`, `grant`, `observe` and the lifecycle verbs sign the no-expiry sentinel
unless you pass `--duration <seconds|7d|36h|2w>` (units `s m h d w`), which opts into a finite
expiry. Grant, observe and lifecycle verbs **preserve** the authority's existing expiry (they
have no `--duration`).

**Duration ceiling.** The ceiling applies only to `--duration`. The default is **unlimited**; set
one if you want to cap opt-in expiries. Resolution, first match wins:

1. `--max-duration` on `bh hq authority rebind` (seconds or e.g. `7d`)
2. `hq.sql.authority_max_duration_s` in the operator settings file (read only through
   `BH_HQ_OPERATOR_SETTINGS` or `--operator-settings`; never a frame or fleet key)
3. env `BH_HQ_AUTHORITY_MAX_DURATION`
4. unlimited

A duration above the ceiling is refused with the ceiling and its source in the message. The
same ceiling applies to the SQL and Git backends and to Git fleet-config publication. Frames
enforce each signed `expires_at` and have no maximum of their own, so an opt-in 7 d or 30 d
authority still fences after it lapses.

**Upgrading from 0.23.x.** An authority signed with an expiry by 0.23.x stays expiring until one
`rebind` without `--duration` re-signs it. Git HQs are the common case: 0.23.x grants were
hard-coded to 1 h, so do one `rebind` after upgrading.

Read-only surfaces:

- `bh hq authority status` reports `mode` and its source, plus `expires_at`, `expires_in_s`,
  `expires_in`, `revision`, `config_bound` and `expiring_soon`. It works on a runtime host and
  with `BH_HQ_OPERATOR_SETTINGS`, on the SQL and Git backends, and still reports once the
  authority has expired. It also reports [whether the head is signed](#authority-signed).
- `bh hq authority check` (floor from `--min-remaining` or `BH_HQ_AUTHORITY_MIN_REMAINING`)
  exits non-zero, with the exact rebind command, when an expiring authority is expired, not
  bound to the latest config head, or has less than the floor left. It exits 0 when healthy. In
  trusted mode it reports `OK: ... not enforced (trusted)` instead. Use it in scripts and as the
  release-upgrade preflight.
- `bh work claim|check|submit|merge`, `bh plan file` and the start of every validation gate
  print one stderr `WARN` line when an **expiring** authority is inside the lead time
  (`BH_HQ_AUTHORITY_WARN_WITHIN`, default `24h`; environment-only because a fleet edit moves the
  config head and a new host key breaks older readers of a shared HOST file). A non-expiring
  authority prints nothing, and a warning never fails a command.
- `bh doctor` reports the mode, and an `HQ authority expiry` section: WARN inside the lead time,
  FAIL when expired or config-unbound.

#### Is the head signed? {#authority-signed}

`bh hq authority status` reports on the head it prints in `revision`. Run it before and after a
signed publication:

| Field | Meaning |
|---|---|
| `signed` | `true` only when this command **verified** the head's operator signature against this host's pinned operator key. A signature that is merely present is `false`. |
| `signature_status` | `verified` (the only `signed: true` value), or why not (below). |
| `signer_fingerprint` | The `SHA256:...` fingerprint of the key that made the signature, or `null` unless `verified`. |

| `signature_status` when `signed` is `false` | Meaning |
|---|---|
| `unsigned` | The head carries the key-less `unsigned:trusted` marker. |
| `invalid` | A signature is present and does not verify under the pinned key: another key signed it, or the signed record differs. |
| `no_pinned_key` | This host pins no usable operator key, so nothing was checked. Set `hq.api.operator_public_key` (`hq.route: api`) or `hq.sql.runtime_operator_public_key` (SQL). |
| `unavailable` | The check could not be completed, for example a failed read or a head that moved on the api route. Run `status` again. |
| `unsupported_backend` | A Git HQ, where `status` has no head-signature check. It does not mean the head is unsigned. |

- The check does not depend on the authority mode. A trusted host reports `signed: false` for the
  unsigned head that key-less publication leaves, and verifies a signed head as any host does.
- An Ed25519 signature does not name its signer, so the fingerprint is known only when the
  signature verifies. For any other signer it is `null`; the pinned key's fingerprint is never
  shown in its place.
- On the SQL route the signature is read from the committed row at `revision`. On `hq.route: api`
  it is verified from `GET /authority`, and the verdict counts only if that read still has the
  head and state `status` printed.
- A host in `signed` mode still refuses to read an unsigned or wrongly signed authority: `status`
  then exits non-zero and prints no JSON. Treat that as not signed.

### Rebind {#authority-rebind}

`bh hq authority rebind [--expected-revision N] --operator-key <key> --confirm` re-signs the
current authority against the current config head (revision + 1, policies re-projected). Use it
after a frame-relevant config edit fences frames, to convert a 0.23.x expiring authority into a
non-expiring one, and as the step that moves a fleet back to signed. `bh hq authority renew` is
a **deprecated alias** that prints a deprecation line. `rebind` is a value of the existing
`action` argument of the `hq.authority` operation, so the operation catalog and wire contract
are unchanged.

**The operator client certificate (`hq.route: api`, `bh-vu6vpc`).** Over the api route the
Gateway binds the rebind routes (and every other operator mutation: `release-policy`,
`publish-manifest`, the release-catalog import, the join's `POST /incarnations`) to the
`operator` kind, so the `--operator-key` signature alone is not enough: the call must also present
the operator's mTLS client certificate. Set `hq.api.operator_cert` and `hq.api.operator_key`
(absolute PEM paths, host-scoped) on the operator host; bh presents that pair on the operator
routes only and keeps `hq.api.client_cert` for everything else. Without it the host presents its
own certificate and the Gateway answers 403 "principal is not bound to this route". The fence
notice a fleet-config publish prints names this requirement next to the rebind command. See
[`hq.api`](CONFIGURATION.md).

**Re-binding a frame grant (`--frame`, SQL HQ, `bh-2chzr`).** A plain rebind keeps every frame
grant's `config_revision`, so it never re-admits a frame to a changed hive policy. A grant whose
revision differs from the hive's signed `frame_policy.config_revision` cannot take that hive's
lease: adopt refuses with "signed frame policy is not bound to this frame's active grant", the
receiver and the placement director refuse it too, and `bh host eligible --hive <prefix>`
reports it as the failing predicate `hive_policy_bound` (with both revisions and the repair).
The repair is

```sh
bh hq authority rebind --frame <frame> --expected-revision <R> --operator-key <key> --confirm
```

which rebinds as above and also sets that frame's active and candidate grant `config_revision`
to the revision the current config's `managed_repos[].frame_policy` entries carry. It refuses,
publishing nothing, when no hive has a frame policy or when hives carry different revisions
(align them in `fleet.yaml` first). Only the revision changes: holder, instance, key, epoch and
audience stay, so the frame keeps its incarnation and replay floor. A signed-liveness frame's
next heartbeat carries the new revision; until it lands (one beat interval) its older beats no
longer verify. In trusted mode `--operator-key` may be omitted; signed mode still requires it.
Git HQ refuses `--frame`: re-grant the frame with `bh hq authority grant`.

**The frame's principal (`bh-vjfwrc`, `bh-fkuzyn`).** A frame's SQL principal
(`frame_<hash>`) is **minted once, when its incarnation is admitted and registered**, as a hash
over the grant's authority fields at that moment (`sql_principal`, `config_revision` included),
and is **persisted in `hq_principal_registry`**. It is not a function of the current grant: a
`--frame` rebind moves the grant's `config_revision`, so the name the grant *derives* changes,
but the incarnation keeps the principal it was registered under. Readers resolve it from the
registry by the incarnation key (frame, holder, instance, epoch, signer). What the operator has
to do depends on the hq-service release:

- **hq-service v0.1.9 and later (`bh-hq-2n6v`, "mint once").** `GET /eligibility/{frame}`
  returns the registered principal, and its `route` names the registry row's carrier, signer
  fingerprint and `instance_ref`. bh 0.44.2 and later (`bh-fkuzyn`) takes the frame's session
  principal from that response, after checking it against the verified grant: the served grant
  is the signed one (frame and holder), the epoch is the grant's, the route's signer is the
  granted key and its instance is the grant's instance (a mismatch is `identity_mismatch`; a
  null route is `unprovisioned_principal`, as before). A route without `instance_ref` (v0.1.7,
  v0.1.8) is not registry-bound, so there the served principal must still be the derived one,
  exactly as before. bh derives a principal with
  `sql_principal` only to name a NEW incarnation (`register_incarnation`, `bh host join`). A
  frame rebind's plan lists `summary.principals_kept` (`[{slot, epoch, principal}]`, each routed
  slot's registered principal) and no `routes_carried`; it writes no registry or live row.
  bh therefore neither refuses the rebind nor asks for a Gateway edit: **the frame's Gateway
  binding (`hq-authn.json`) stays valid.** The plan and the apply print what was kept, and when
  the rebound grant derives another name than the kept one they remind you that a frame still
  on bh older than 0.44.2 re-derives its principal and is refused `unprovisioned_principal`
  until it is upgraded. A route an older hq-service left under its first principal (a v0.1.7
  rebind) is found there without a repair rebind.
- **hq-service v0.1.8 (`bh-hq-c9s`, Option B).** The rebind carries the frame's registry route
  and its liveness rows to the newly derived principal in the same commit as the authority, and
  lists them in the plan's `summary.routes_carried`. If it cannot (a legacy signed-inbox route,
  the new principal already registered, or a service account without `UPDATE` on
  `hq_principal_registry`), it refuses `rebind_would_orphan_route` and writes nothing; bh prints
  the reason and what to do. Re-running the frame rebind on such a service also repairs a frame
  an older hq-service already orphaned. **Upgrade note:** v0.1.8's operator publication account
  needs `UPDATE` on `hq_principal_registry` in the runtime database; v0.1.9 needs none. The
  principal changes, so **re-point the frame's Gateway binding (`hq-authn.json`) to
  `principal_after`** after the apply; the apply prints `principal_before` / `principal_after`
  in its JSON and this instruction on stderr, so it is seen without `--plan` too. A frame on bh
  0.44.2 or later follows the carried name through eligibility as well.
- **Older hq-service (no `principals_kept`, no `routes_carried`).** bh refuses a frame rebind
  that renames, or may rename, any granted slot's principal before anything is signed, instead
  of orphaning the frame: upgrade hq-service (to v0.1.9) first. Each slot is judged by its own
  revision (a candidate behind an already-rebound active is read from the current authority;
  when that read fails the slot counts as changing). bh cannot see the registry, so such a
  service is refused even for a slot with no route to orphan, such as a candidate not yet
  admitted; that over-refusal is deliberate and safe.
- **Direct-SQL route (`bh-hdx4c7`).** The direct-SQL frame never derived its principal after
  admission and `bh-fkuzyn` leaves it as it is: the derived name is used once, at admission, to
  name the frame's account (`'<principal>'@'<frame address>'`), its `hq_principal_registry` row
  and its `frame_<principal>_<epoch>_session` / `_evidence` tables. After that the frame logs in
  as that account, its registry row is found by the authenticated account (`route_at`) and
  matched to the grant by holder, instance, epoch and key, and the director's failover reads the
  registry the same way, which is the registry read hq-service v0.1.9 does too. The SQL route's
  frame rebind publishes the authority and never touches the registry. But an SQL operator host
  cannot tell which hq-service (if any) fronts the same registry, nor which bh its api frames
  run, and hq-service v0.1.8 and frames on bh older than 0.44.2 key a frame by the derived name.
  So the SQL route still refuses a frame rebind that changes a granted slot's derived principal
  (`rebind_changes_derived_principal`, bh's own code; nothing published), naming both principals.
  Where the fleet runs hq-service, rebind the frame from an `hq.route: api` operator host instead
  (above): on v0.1.9 nothing else is needed, on v0.1.8 re-point its Gateway binding.
  **SQL-only fleets:** if no frame of this HQ is served through hq-service, assert that for the
  one invocation with `BH_HQ_REBIND_SQL_ONLY_FLEET=1 bh hq authority rebind --frame <frame>
  ...`. The rebind then publishes and only the grant's `config_revision` moves: the frame keeps
  its provisioned account, grants, registry row and session/evidence tables, needs no new
  credential, and keeps renewing its session row and stays eligible. The provisioned name then
  differs from the derived one, so **a frame rebound this way can move to `hq.route: api` only
  against hq-service v0.1.9 or later** (with bh 0.44.2 or later on the frame), which finds it by
  incarnation; v0.1.8 would look it up by the derived name. The opt-in is an environment
  variable, not a flag, so the published wire catalog is unchanged in a patch release.
  Re-running the rebind is safe, including on a grant an earlier rebind already moved: a rebind
  that changes no derived principal publishes without the opt-in and leaves the frame's route
  alone. `bh hq authority release-upgrade check` names the incarnation's registered principal
  (and its tables), not the derived one. When more than one registry row matches the incarnation
  (only possible on a hand-edited registry missing its UNIQUE `incarnation` key), `check` keeps
  the derived principal and adds `ambiguous_registered_principals` listing the candidates. A
  rebind that moves the derived principal prints a stderr reminder that the frame keeps its
  provisioned principal.

`bh host eligible --hive`'s `hive_policy_bound` repair carries this as `repair_caveat`, and the
fleet-config publish fence notice prints it as its `caution:` line.

**Deploy order for "mint once" (`bh-fkuzyn`, hq-service `bh-hq-2n6v`).**

1. Deploy **hq-service v0.1.9** (every replica that serves operator applies together; do not run
   v0.1.8 and v0.1.9 apply replicas side by side, since v0.1.8 carries a rebound frame's route
   to the re-derived name and v0.1.9 keeps it; reads are safe on either).
2. Install **this bh (0.44.2 or later) on every frame and operator host**. A bh 0.44.1 or older
   frame re-derives its principal from its current grant, so after a principal-changing rebind
   it calls under a name nothing routes (`unprovisioned_principal`). A bh 0.44.1 or older
   operator host refuses such a rebind against v0.1.9 (its plan has no `routes_carried`) and
   tells you to upgrade hq-service to v0.1.8, which is wrong for v0.1.9: upgrade bh instead, and
   do not work around that refusal while any frame runs 0.44.1 or older.
3. Only then apply **principal-changing frame rebinds** (`bh hq authority rebind --frame`). No
   Gateway binding edit follows.

**Previewing a rebind (`--plan`, `hq.route: api`, `bh-hb75g`).** `bh hq authority rebind
--plan [--frame <frame>] [--duration ...]` prints hq-service's rebind plan and writes nothing; it
needs no `--confirm` and no `--operator-key`. The JSON shows the authority head the plan was made
at (`revision`), the `next_revision`, `config_moved` and a `summary` with `config_head_before` /
`config_head_after` and, with `--frame`, the grant's `config_revision_before` /
`config_revision_after` and either `principals_kept` (hq-service v0.1.9, `bh-hq-2n6v`) or
`routes_carried` (v0.1.8, `bh-hq-c9s`). With `--frame` it also shows `principal_before` /
`principal_after` (the kept principal on v0.1.9, else computed by bh), per-slot
`principal_slots`, `principal_changes`, `carries_routes`, `keeps_principals`, `principals_kept`,
`derived_moves` (kept slots whose rebound grant derives another name) and either
`gateway_binding` (the Gateway re-point a v0.1.8 rename needs) or `apply_refused` (the refusal
the apply would meet: an hq-service that neither keeps principals nor carries routes, one that
would carry a route to another principal than bh derives, or a kept principal of another
epoch); the same sentences are printed to stderr. The SQL and Git routes publish a rebind
in one step and refuse `--plan`.

### Publishing a host manifest on `hq.route: api` {#publish-manifest}

On `api`, a manifest `bh host init` publishes (`PUT /manifests`) is committed to the fleet config
but not served: the config hq-service serves is the one the authority pins, and a signed fleet
refuses the `PUT` outright. `bh hq authority publish-manifest` is the operator operation that
commits the manifest AND rebinds the authority onto the config head that commit makes, in one
signed plan/apply (hq-service v0.1.3 `POST /manifests/{host_id}/publish/{plan,apply}`,
`bh-hb75g`). There is no separate rebind step.

```sh
bh hq authority publish-manifest --manifest HOST_ID.yaml --plan
bh hq authority publish-manifest --manifest HOST_ID.yaml --confirm [--operator-key <key>]
```

- `--manifest` is the file `bh host init` leaves on the frame (`<hq>/hosts/HOST_ID.yaml`; it
  prints the path). Without it, `--frame HOST_ID` reads that path under this host's HQ
  directory. `--frame` with `--manifest` must name the manifest's own `host_id`.
- `--plan` writes nothing and needs no key or `--confirm`. It prints `host_id`, `path`,
  `manifest_sha256` (the document the service will write), `config_head` (the head now),
  `config_head_after` (the head the publication makes, which the signed record binds),
  `config_published` (`false` when the config already holds this exact manifest, e.g. after the
  frame's `PUT`: only the rebind runs) and `signature_needed`.
- `--confirm` plans again, signs the plan's `signing_input` with `--operator-key` (the same
  signer as `rebind`) and applies. A signed fleet requires the key. In a trusted fleet the key
  keeps the authority operator-signed (below); omit it only in a key-less trusted fleet. The
  answer has `outcome` (`accepted`, or `replayed` for a publication already applied), the new
  authority `revision` and `config_head`.
- **Not atomic, safe to repeat.** hq-service commits the config, then the authority. If the
  apply's outcome is unknown or it fails transiently, bh sends the same apply again (twice):
  that completes a publication that stopped between the two commits. If it still fails, run the
  command again: the new plan sees the committed manifest and only rebinds.
- Refusals name hq-service's code and what to do: `stale_revision`, `plan_expired`,
  `plan_mismatch` and `committed_unreadable` mean run it again (a fresh plan);
  `operator_apply_disabled` means the service runs without `-operator-apply`;
  `operator_signature_required` / `operator_signature_invalid` mean a missing or wrong
  `--operator-key` (the refusal says why the signature is required: a signed fleet, an
  operator-signed authority, or `can_sign`); `working_set_dirty` needs an HQ administrator; a
  404 means the service is older than v0.1.3.
- The SQL and Git routes refuse it: there `bh host init` publishes and `bh hq authority rebind`
  moves the authority.

**Keeping a trusted fleet signed (`bh-j7pdz`, hq-service v0.1.4).** With `--operator-key`,
`publish-manifest`, `rebind` and `release-policy` send `can_sign: true` in the plan request (the
plan then answers `signature_needed: true`) and always sign the apply, so the authority stays
operator-signed and every host in the default signed authority mode keeps reading it. hq-service
v0.1.4 refuses any unsigned publication over an operator-signed authority. Against an older
service that refuses `can_sign` as an unknown field, bh plans again without it and still signs.

### Publishing fleet config on `hq.route: api` {#publish-config}

`bh config set --scope fleet` (and the other fleet-config writers) publish over
`POST /hq/lifecycle/v0/config/{plan,apply}` (hq-service v0.1.14), presenting the operator client
certificate when `hq.api.operator_cert` is set.

- bh runs the SQL publisher's carrier, host-only, secret, schema and plugin checks first. A
  refused value sends nothing.
- **Signatures are not wired yet.** When the plan needs the operator's signature (a signed fleet,
  or a trusted fleet whose authority is operator-signed), bh stops before the apply, changes
  nothing, and tells you to publish over the SQL route (`BH_HQ_ROUTE=sql`).
- Frame grants the publication fences are printed before the apply, which then continues.
- A `stale_revision` names `bh hq authority rebind`. Read the config again and rerun; if it is
  refused again, hq-service still serves the config head of the last rebind, so rebind.
- A snapshot that is already the committed config succeeds with nothing published and nothing
  applied.
- **A publication that loosens trust is refused before any write**, whatever produced it
  (`config set`, `config unset`, `mode-*`, `profile-*`): run it with `BH_HQ_ROUTE=sql`. bh
  compares the value in effect before and after for `hq.trust_profile`,
  `hq.default_authority_mode`, `hq.admission_policy`, `hive.write_policy`,
  `work.integration.mode` and `work.enforce_signing` (fleet and per hive),
  `work.validation_trust`, a hive's `frame_policy.requires` and `allowed_signers`. A value bh
  does not know counts as looser. Some changes are refused although they loosen nothing: any
  change to a live `work.validation_trust` entry other than turning it off or removing passes
  (`accept` to `shadow`, dropping an `accept_at` column, adding a `shadow` entry), and any
  changed `frame_policy.requires` value, raising `max_sessions` included. Other tightening is
  published. The rule judges one publication at a time: it does not see a loosening made in two,
  such as removing a hive entry or its `frame_policy` and adding it back looser, and it treats a
  hive renamed in both prefix and repository (or in prefix and the letter case of its org) as
  new, judged against the fleet defaults.
- The rule guards what is published, not what a host learns. A host whose authority mode is
  `trusted` takes a looser committed `hq.trust_profile` or `hq.admission_policy` on any config
  read (`bh config get` included), on this route as on SQL and Git HQ.
- `mode-*` and `profile-*` given `--operator-key`, or run on a signed host, are refused on this
  route before any request.
- hq-service refuses to add or change a workspace document, and YAML outside what a ruamel
  publisher emits (comments, non-ASCII, tags, anchors, block scalars); use the SQL route for
  those.

**When the apply is refused** with a code hq-service can also answer after committing the config
(`stale_revision`, `working_set_dirty`), bh reads the committed config and asks for a fresh plan,
which writes nothing. It then says which holds: nothing was changed, the config is committed but
the authority is not bound to it (`bh hq authority rebind`), the config is committed but the
binding could not be read, or it cannot be told.

**When the reply to the apply is lost or unreadable**, bh sends the same bytes again, then
compares the committed config with what it sent. If neither settles it, the command fails with
"the outcome is unknown" and the publication id; read the config again and rerun if the change is
missing. The apply body holds the whole fleet config and is kept, readable by its owner only, in
`$BH_HOME/state/hq-publications/<publication id>.json`; it is removed once the outcome is known
or it can no longer be applied. bh refuses a `hq-publications` directory that is a symlink, is not
yours or is looser than 0700.
A body left by an unknown outcome stays until you delete it. No command resends it.

### Fleet-config edits and the bound head {#config-edit-tolerance}

The SQL authority is signed against one config head (H0) and carries a `hive_policies`
projection. Since 0.23.1 (`bh-u67ve`) a frame, and the receiver, keep accepting the authority
after a **later** fleet-config publish (H1) that changes nothing a frame enforces, instead of
fencing every frame until the operator rebinds. The test is
`beadhive.hq_hive_policy.config_head_tolerated`, behind
`SqlRuntimeAuthority.bound_config_at` (`src/beadhive/hq_sql_runtime.py`). H1 is tolerated only if
all of these hold; anything else, or any doubt, still fences with "HQ config and authority
publications are not bound":

- same config backend and generation, and H1 descends from H0 (`HAS_ANCESTOR`). A **non-descendant
  head** (rewritten history) fences;
- H0 still re-verifies (document hashes, digest, witness, pins);
- every document other than `fleet.yaml` is byte-identical: `hosts/*.yaml`, `allowed_signers`,
  `beadyard.json`. Any change there fences, as does a changed **beadyard identity**;
- the ordered `managed_repos` identity (provider, org, repo, **prefix**, **kind**, upstream) is
  equal, and the policy projection of H1 rebased onto H0 equals the signed one, so any
  `frame_policy` change fences.

So an edit such as a managed repo's `work.validation_bypass` no longer fences, while a
`frame_policy`, prefix, kind, repo identity, beadyard identity, `hosts/*` or `allowed_signers`
change still needs an operator rebind. **Frames keep enforcing the signed H0 snapshot**, never H1,
and the frame's own fresh config fence pins the head it actually read. Expiry (when opted in), the replay
floor and signatures are unchanged. The signed format is unchanged:
this is verifier-side only.

`bh hq authority status`, `check`, `bh doctor` and the publish notice use the same predicate
(`bh-3h6al`, `src/beadhive/hq_authority_expiry.py`, `SqlFleetConfigRevisionStore.tolerated_bound_at`):
`config_bound` is true for a tolerated head, so a tolerated edit no longer reads as unbound.

**Rollout order: receivers first.** A 0.23.0 frame or receiver still fences on any head move.
Upgrade the receivers, then the frames, before relying on tolerance. Until every verifier is
upgraded, an edit still fences the not-yet-upgraded ones.

**Trust delta.** The key-less SQL config publisher can now commit `fleet.yaml` edits that frames
do not enforce without fencing them (it could already commit them; frames fenced). It still
cannot change a `frame_policy`, managed hive identity, host manifest, `allowed_signers` or
beadyard identity, nor rewrite history, without an operator rebind.

### Rebinding from an operator host (for example the laptop) {#authority-laptop-renew}

A released `bh` builds its control plane from the running host's `host.yaml`. An operator host
whose `host.yaml` has no `hq.sql.authority_writer` binds it from a file instead, with
`BH_HQ_OPERATOR_SETTINGS=<file>` (or `--operator-settings <file>`, which wins over the env var)
on `bh hq authority rebind|grant|observe|bind-beadyard|status|check|mode|mode-trusted|mode-signed|join`,
`bh host release-upgrade plan|apply|check` and, from wire 2.9.0 (`bh-siluj`), the frame lifecycle
verbs `bh host admit|cordon|drain|park|resume|quarantine|frame-retire|emergency-admit|emergency-revoke
plan|apply|check`. This is what lets an operator host that is also a frame (its own `host.yaml`
binds `hq.sql.runtime`, which the authority writer refuses) run them: the file's plane replaces
the host's, and `hq.authority_mode` follows the same file. The file is JSON or YAML:

```json
{
  "hq": {
    "sql": {
      "reader": {"host": "hq.example.net", "port": 3306, "database": "beadhive_hq",
                 "user": "reader", "tls_mode": "required", "server_name": "hq.example.net",
                 "ca_file": "/abs/path/ca.crt",
                 "credential": {"config_path": "/abs/fnox.toml", "profile": "hq", "key": "READER"}},
      "authority_writer": {"host": "hq.example.net", "port": 3306, "database": "beadhive_hq_runtime",
                           "user": "authority_writer", "tls_mode": "required",
                           "server_name": "hq.example.net", "ca_file": "/abs/path/ca.crt",
                           "credential": {"config_path": "/abs/fnox.toml", "profile": "hq", "key": "WRITER"}},
      "runtime": null,
      "runtime_backend_identity": "<pinned>", "runtime_generation": "<pinned>",
      "runtime_operator_public_key": "ssh-ed25519 AAAA..."
    }
  }
}
```

Credentials stay references (fnox config path, profile and key); the file holds no secret. It is
refused with an error naming the key when `hq.sql.runtime` is set or `hq.sql.authority_writer` is
missing, so it cannot make a frame an authority writer. Rebinding from such a host:

```sh
BH_HQ_OPERATOR_SETTINGS=settings.json bh hq authority status      # note `revision`
BH_HQ_OPERATOR_SETTINGS=settings.json bh hq authority rebind \
  --expected-revision <revision> --operator-key <key> --confirm
```

In trusted mode the same host needs no `--operator-key`. Set `hq.authority_mode: trusted` in the
operator settings file (or `BH_HQ_AUTHORITY_MODE=trusted`) and key-less operator commands publish
the unsigned marker.

### Fleet default mode and open admission {#fleet-authority-mode}

The fleet default is the committed `hq.default_authority_mode` in `fleet.yaml`. Frames whose
`hq.authority_mode` is `inherit` follow it.

```sh
bh hq authority mode                                            # show mode, source, fleet default
bh hq authority mode-trusted --operator-key <key> --confirm     # once; then work key-less
bh hq authority mode-signed  [--operator-key <key>] --confirm   # back to signed
```

The value rides in the `action` argument of the existing `hq.authority` operation, so the
operation catalog and wire contract are unchanged.

**Carrier.** `hq.default_authority_mode` is part of the frame-relevant set that
`config_head_tolerated` compares, so on SQL HQ a change fences signed frames until the authority
is re-signed against the new head; `mode-trusted` publishes the key and then runs a signed
`rebind`. On Git HQ the config carrier commit is itself operator-signed. A frame therefore learns
`trusted` only from a read whose operator signature or binding it verified: a key-less HQ writer
cannot downgrade a signed fleet (its edit fences signed frames on SQL HQ and is refused by a
signed Git guard). Lowering to `signed` is always taken. The signed authority state is untouched
(0.23.x `validate_state` needs its exact key set).

**Learning.** Each host persists the learned default in
`$BH_HOME/state/hq-fleet-authority-mode.json`; the resolver costs one `stat` per call. SQL frames
learn on every verified authority or config read (eligibility, receiver). A host that meets an
unsigned record before it has learned anything (a frame joining after the fleet went trusted)
walks back to the newest operator-signed authority (SQL, up to 64 commits) or config commit (Git)
and learns that one's default. Git frames otherwise learn on their next config-carrier read: run
`bh hq authority mode` on the frame. On `hq.route: api` a host pinned `trusted` also learns it
from an unsigned authority ([below](#trusted-fleet-api-hosts)).

**Open admission.** In a trusted fleet
`bh hq authority join [--frame <host_id> --public-key <key.pub>] --confirm` admits a frame
directly: one key-less authority write records its holder identity, instance and runtime key
from its committed host manifest as an ACTIVE, declared incarnation (audience and conformance
profile copied from the fleet), with no grant record, no `observe` or `lifecycle admit`
enrollment and no operator key. Frame registration (`publish_host_manifest`) runs it
automatically when the frame holds HQ authority-write access (`BH_HQ_OPERATOR_SETTINGS`);
otherwise it prints the `join` command to run where HQ is writable. Cordon, drain and retire act
on the record as on any other. A signed fleet refuses `join`. Since `bh-sfp9o.4` the trust
profile's admission rule also decides: `join` admits under `open` and `trusted` (and in a
trusted fleet that names no profile, as 0.24.0 did), and is refused under `verified`,
`attested` or `hq.admission_policy: manual` ([Admission](#trust-profile-admission)).

**Publishing the registration on its own.** `bh hq publish-registration [--dry-run]` runs
only that publication (the join first in a trusted fleet), for the frame whose beadyard-bound
`bh host adopt` was refused `bound_registration_required`. It needs this host's identity, its
config and, on Git and SQL HQ, its committed `bh host init` manifest. It runs no
`git workspace update`, bead sync or adopt, and no hive store can block it: in a trusted fleet
the join's advisory writer-placement report reads the hives, and a hive it cannot read is
skipped. `--dry-run` prints the ordered plan and
writes nothing. `bh host provision --push` publishes the same registration, but only as a final
step after the whole provision.

*On `hq.route: api`* the join is split between two seats: the operator registers the
incarnation (`POST /incarnations`) and the frame admits itself (`POST /admissions/{frame}`).
`join --frame <host_id>` naming a host other than this one is the operator's half alone; it
registers and reports `registered: true, admitted: false`. Otherwise each half the caller's
`hq.api` credential is not bound for is skipped, whether hq-service refuses it
(`caller_not_bound`) or the Gateway does (v0.1.1+, a bare 403 `principal is not bound to this
route` or `the caller is not bound as …`). Any other refusal, or a credential bound for neither
half, fails the join (bh-garne).

*Signed admission on `hq.route: api`* (`bh-j7pdz`, hq-service v0.1.4). Over an operator-signed
authority hq-service refuses the frame's unsigned admission (`operator_signature_required`). The
frame's `join` then plans it (`POST /admissions/{frame}` with `"plan": true`) and writes the
hand-off file `$BH_HOME/state/hq-admission-<host_id>.json` (`--record <file>` names another),
reporting `admitted: false, signature_needed: true` and the command to run next. The operator
reviews and signs that file with `bh hq authority sign-admission --record <file> --operator-key
<key> --confirm` (without `--confirm` it only reviews). The review reads the current authority
and refuses a plan that is stale, expired, or changes anything but this frame's grant. The
frame's next `join` applies the signed plan. All three steps fit in the plan's 15-minute window.
The admission route is frame-bound at the Gateway (`hqOwnFrame`), so the operator never calls
it and the frame never holds the operator key (UPGRADING bead-frame-03, J10a-J10c).

*Limit.* Open admission is an authority step only. A new SQL frame still needs its DB account,
inbox and session tables provisioned (`hq_open_admission.request` computes the record that
authority needs); that is infrastructure the operator or director provisions, not something
`join` does.

**Pinned signed frames.** A frame pinned `hq.authority_mode: signed` in a trusted fleet refuses
to work, fail closed, with a message naming both fixes (unpin to `inherit`, or the operator runs
`mode-signed`); `bh doctor` shows the same line.

### Trusted fleets and `hq.route: api` hosts {#trusted-fleet-api-hosts}

A key-less `publish-manifest`, `rebind` or `release-policy` in a trusted fleet leaves the
authority hq-service serves **unsigned**. Which hosts can read it depends only on the host's own
authority mode (`bh-tat5i`, `bh-obx3g`):

- **A host in signed mode** (the default, or `inherit` before it has learned a trusted fleet)
  refuses every api read of that authority, fail closed, with `authority_signature` and a
  message that names `hq.authority_mode: trusted` and this section. It learns nothing from the
  unsigned record: no fleet default is recorded and `bh hq authority join` refuses with the same
  message. This is the refusal even when the host sets no `hq.api.operator_public_key`
  (`bh-2lov5r`); a **signed** authority read without that key is still refused as unverified.
  A signed host never accepts an unsigned authority; there is no setting that changes that.
- **A host pinned `hq.authority_mode: trusted`** (or `BH_HQ_AUTHORITY_MODE=trusted`) accepts it
  and, from the config that authority binds, adopts the committed fleet default
  `hq.default_authority_mode: trusted`. Its first `bh hq authority join` (or
  `bh hq publish-registration`, `bh host provision --push`) reads the config first, so open
  admission works with no hand-written `hq-fleet-authority-mode.json`. The record is stored with
  `via: api-trusted-pin` and counts only while the pin holds: unpin the host to `inherit` or
  `signed` and it reads as `signed` again, so a host that does not trust unsigned records itself
  never follows a trusted fleet it learned this way.

To bring a host into a key-less trusted fleet, pin it trusted before its first api read:

```sh
bh config set hq.authority_mode trusted --scope host
```

To keep signed-mode hosts working instead, keep the authority operator-signed: pass
`--operator-key` to every `publish-manifest`, `rebind` and `release-policy` (see
[Keeping a trusted fleet signed](#publish-manifest)), or re-sign it with
`bh hq authority rebind --operator-key <key> --confirm`.

### Admission public keys {#admission-public-keys}

Operator and candidate runtime keys are one OpenSSH public-key line:
`ssh-ed25519 <base64> [comment]`. The comment is optional and free-form, and it may contain
spaces, such as the `Jane Doe's MacBook Pro` that `ssh-keygen -C` writes. The fingerprint
ignores the comment, as `ssh-keygen -lf` does, so SQL and Git HQ agree on the same key. The
stored record keeps the line verbatim. `authorized_keys` options before the key type, other
key types, and text spanning several lines are refused (bh-k1jwq).

A SQL candidate grant validates both keys before it reads or writes the authority. The refusal
names the key and the defect, for example `SQL candidate grant: operator public key
(runtime_operator_public_key) invalid: key type is not ssh-ed25519`. It never echoes key
material or the comment. `SQL candidate grant unavailable` therefore no longer stands in for a
malformed key.

### Switching runbook {#authority-switching}

**Goal: take the factory to trusted with one command.** Upgrade first, then raise the fleet once.

1. Upgrade **every frame and every operator host** to 0.24.0. A 0.23.x frame rejects the new
   fleet key (the fleet schema is strict) and rejects unsigned records, so it would be fenced.
2. On Git HQ, have a trusted operator re-provision the HQ server hooks so they accept unsigned
   pushes (a local-only Git HQ needs nothing).
3. Run, once, with the key: `bh hq authority mode-trusted --operator-key <key> --confirm`.
4. Frames inherit it. Confirm with `bh hq authority mode` on a frame and `bh doctor`. From here
   operator commands need no key, and registering frames are open-admitted.

**Trusting a single frame only.** Set `BH_HQ_AUTHORITY_MODE=trusted` in the environment of every
`bh` process on that host (host daemon, frame bridge, heartbeat), or `hq.authority_mode: trusted`
in its `host.yaml` (a HOST-only key). Unset or `inherit` returns it to the fleet default.

**Back to signed.** Do this while the operator is still trusted, so the key is accepted:

1. `bh hq authority mode-signed --operator-key <key> --confirm` (or `rebind` with the key). This
   removes the fleet key and re-signs the authority with the key.
2. Then switch the operator settings away from trusted (`hq.authority_mode` or
   `BH_HQ_AUTHORITY_MODE`), so later mutations are keyed again.
3. Unpin any frame left on `trusted`, and drop `BH_HQ_AUTHORITY_ENFORCE` if it is set.

A frame pinned `signed` in a trusted fleet refuses to work until step 1 or an unpin.

**Mixed versions.** 0.23.x frames reject the fleet key and unsigned records. Never run
`mode-trusted` before every frame and operator host is on 0.24.0. `mode-signed` removes the key,
so 0.23.x can read the fleet again once the authority is re-signed with the key.

### Deprecated: `BH_HQ_AUTHORITY_ENFORCE` {#unsupported-disabling-hq-authority-enforcement}

`BH_HQ_AUTHORITY_ENFORCE=false` is **deprecated; use `BH_HQ_AUTHORITY_MODE=trusted`**. It still
works, resolves to `trusted` with a deprecation warning, and keeps its **old content waiver**:
unlike the new trusted mode it also ignores cordon, admission state, release pins and caps. It
is UNSUPPORTED, dev/prototype only, and will be removed (`bh-ihckx`, 0.24.1). Unset, empty, or
`true` keeps the default; any other value is an error and `bh` exits with status 2.

What the legacy switch waives on that host, beyond trusted's signature, expiry and head binding:

- the authority-derived eligibility predicates (`authority_available`, `admitted_active`,
  `not_cordoned`, `reviewed_admission_or_emergency`, and the desired-state halves of
  `current_frame_incarnation`, `beadyard_binding`, `release_matches`, `conformance_pass` and
  `capabilities_match_admission`), which become satisfied-with-warning;
- in hive-lease ownership reads: admission state, cordon, and per-hive policy validity.

Signatures, the replay floor and the principal-to-incarnation route stay checked where a
signature is present. While it is set every `bh` command, the host daemon and the frame bridge
print a stderr banner, `bh doctor` lists a WARN, `bh hq authority status` includes
`"enforcement": "disabled"`, and `bh host eligible` marks each waived predicate `waived`.

**Trust delta.** With the legacy switch the frame accepts work with no valid operator authority
and no cordon, so it is self-asserted. The scope is one host and one process environment, never
the fleet. Prefer `trusted`, which honors cordon. Re-enable enforcement everywhere before
admitting new executors; this is the same gate as the
[hive-writer partitioning ADR](design/hive-writer-partitioning-adr.md#binding-conditions)
binding conditions 13 (no single-executor escape survives admission of another executor) and 18
(state and work travel together).

### Trust profiles {#trust-profiles}

Since `bh-bc2rj` a fleet also carries a **trust profile**, the fleet key `hq.trust_profile`. The
profile sets five knobs together (authority, admission, placement, the off-primary write
policy and tenure) and a capability ceiling. The two **authority modes above are the profile's
first column**: `open` and `trusted` run the `trusted` mode, and `verified` and `attested` run
the `signed` mode. Profiles are ordered by the trust they require of the environment, least to
most.

| Profile | Authority (first column) | Admission | Placement | Writes off-primary | Tenure | Revocation latency | Capability ceiling removes |
|---|---|---|---|---|---|---|---|
| `open` | `trusted` mode, and any host with HQ write access holds `admin` | on registration | self-place, no director fallback | `open` | `hq.tenure` ceiling, default 24 h | next successful refresh | nothing |
| `trusted` | `trusted` mode | `bh hq authority join` | self-place, else the director | `forward` | the hive's `failover_after` | one refresh interval | nothing |
| `verified` (default) | `signed` mode | operator-granted | director CAS only | `forward` | `min(hq.tenure, failover_after)` | one refresh interval | `admin` without the operator key; self-placement |
| `attested` | `signed` mode; a finite `--duration` is operator practice, not enforced | granted plus three fresh heartbeats | director CAS; the failover loop is `host.daemon.failover.enabled` on the director host, not the profile | `forward`; `author` needs a fresh heartbeat | heartbeat TTL, no offline grace | immediate | `admin` without the operator key; self-placement |

What ships with the key:

- **Default.** With `hq.trust_profile` absent the fleet runs `verified`, which is exactly
  0.24.0. A fleet that set `hq.default_authority_mode: trusted` keeps that authority mode: an
  explicit `hq.default_authority_mode` overrides the profile's authority column.
- **Publishing.** `bh hq authority profile` shows the effective profile. `bh hq authority
  profile-<name> --confirm` publishes it. Raising trust (towards `open`) needs the operator key
  once, exactly like `mode-trusted`. Lowering it always takes effect. `verified` removes the
  key from `fleet.yaml`.
- **How frames learn it.** A frame whose authority mode is `trusted` honours the committed
  `hq.trust_profile` as-is, raises included: trusted authority means unsigned content is
  honoured, as it already is for every other fleet key. A frame in `signed` mode learns a
  looser profile only from an operator-authorised read (the operator-signed config commit on
  Git HQ, the head the signed authority is bound to on SQL HQ), and always learns a stricter
  one. On SQL HQ the key is frame-relevant: a key-less edit that loosens it fences signed frames
  until the operator re-signs authority, and an edit that tightens it is tolerated and learned.
- **Live now.** The authority column; admission ([below](#trust-profile-admission)); the
  capability ceiling (under `verified` and `attested` a host without the operator binding,
  `$BH_HQ_OPERATOR_SETTINGS`, loses `admin` and `place`, so placement goes through the director
  CAS only); `admin` for any host with HQ write access under `open`; and the fresh-heartbeat
  requirement on `author` under `attested`. `bh host eligible` reports the result per
  capability.
- **Live now, too:** the off-primary write policy (`bh-sxhnq`, [below](#write-policies)).
- **Self-placement and the tenure cache** (`bh-vl0r3`, `bh-ofszz`) read their knob from the
  resolved profile; see [Self-placement](#self-placement) and [Elected-tenure cache](#tenure-cache).
- **Capability narrowing.** `author` is narrowed to its row (identity, admission, cordon, plus
  the implied authority, role and local-only owner checks) under every profile and with none, so
  an operator or planner host files beads with no new key. `claim` is narrowed only under a
  profile that grants it, `open` and `trusted`; with no profile, and under `verified` and
  `attested`, it keeps main's full frame-eligibility checks. `execute` and `publish` consult
  every predicate under every profile. Every capability honours the local-only owner predicate:
  a local-only hive's beads are written only by its owning host. `bh host eligible` reports the
  decision per capability.

#### The six dimensions {#trust-profile-dimensions}

Read the table one column at a time when choosing a profile. The first five rows are the knobs a
profile sets (an unsigned override can only tighten them); revocation latency follows from them;
the capability ceiling applies after a host's roles are unioned
([Host roles](FRAME-FLEET-MEMBERSHIP.md#host-roles)). Tenure and revocation latency describe the
[elected-tenure cache](#tenure-cache), which is on once a host has learned a profile; a fleet
that names none keeps one HQ read per command.

| Dimension | `open` | `trusted` | `verified` (default) | `attested` |
|---|---|---|---|---|
| **Authority**: are authority rows signed, and who can administer | unsigned; any host with HQ write access holds `admin`; `bh doctor` prints the lab posture | unsigned, content honoured; `admin` follows roles | signed, non-expiring | signed; the profile does not enforce a finite `--duration` (rebind or renew with one by hand) |
| **Admission**: how a host becomes `admitted_active` | registration alone (`hq.admission_policy: open`) | `bh hq authority join` | operator grant | grant plus three fresh authenticated heartbeats |
| **Placement**: who may make a frame a hive's writer | self-place on a hive with no live writer; no director fallback | self-place on a hive with no live writer, else the director | director CAS only | director CAS; the profile does not turn on the failover loop (set `host.daemon.failover.enabled` on the director host, off by default) |
| **Off-primary writes** | `open`: replica data to `refs/dolt/frame/<id>`, never forwards | `forward` | `forward` | `forward` only; `author` needs a fresh heartbeat |
| **Tenure**: how long the cache works without a refresh | `hq.tenure` ceiling, default 24 h | the hive's `failover_after` | `min(hq.tenure, failover_after)` | heartbeat TTL, no offline grace |
| **Revocation latency**: cordon, retire or quarantine reaching a frame | next successful refresh | one `hq.tenure_refresh` interval | one `hq.tenure_refresh` interval | immediate (fresh authoritative reread) |
| **Capability ceiling** removes | nothing | nothing | `admin` and `place` without the operator binding (no self-placement) | `admin` and `place` without the operator binding (no self-placement) |

When tenure lapses, `publish` and `place` refuse in every profile; `author` and `claim` continue
only under `open` and `trusted`. A [`bh hq bd` write](#hq-bd) follows the same split: a frame HQ
reports as not in good standing is refused under every profile, and while HQ cannot be reached
`author` and `claim` writes go on with a warning under `open` and `trusted` only. Trusted
authority with no `hq.trust_profile` is `verified`, the strict side. Full reasoning: the
[trust profiles ADR section 2](design/hq-trust-profiles-and-capabilities-adr.md#2-trust-profiles).

#### Admission {#trust-profile-admission}

Admission is how a registered host becomes `admitted_active`, the predicate every capability
consults. Since `bh-sfp9o.4` each profile's rule is enforced:

| Profile | `hq.admission_policy` | How a registered host is admitted |
|---|---|---|
| `open` | `open` | Registration admits. Frame registration writes the frame's incarnation ACTIVE (the same key-less authority write as `join`) with no join or grant step. |
| `trusted` | `manual` | `bh hq authority join`, which a registering frame with HQ authority-write access runs itself: exactly 0.24.0's trusted-fleet auto-admit. |
| `verified` | `manual` | An operator grant (`bh hq authority grant`, then the `bh host` lifecycle admit). `join` is refused, so an ungranted host stays not admitted. |
| `attested` | `manual` | The operator grant, and then three fresh authenticated heartbeats before `admitted_active` holds. A beat landing at or past the previous beat's TTL restarts the count; a latest beat that is stale or unauthenticated when read attests nothing. |

- **The fleet key.** `hq.admission_policy` (`manual` | `open`) in `fleet.yaml` overrides the
  admission knob. Unset, the profile supplies it. Like a per-knob override it may only require
  **more** trust: `manual` under `open` or `trusted` makes admission operator-granted, `manual`
  under `attested` keeps the heartbeat count, and `open` under `verified` or `attested` is
  refused unless the operator key signs it (frames learn a loosening value only from an
  operator-authorised config read, and learn a tightening one from any verified read). The
  learned value is kept per host in `$BH_HOME/state/hq-fleet-admission-policy.json`.
- **0.24.0 fleets.** A fleet that set `hq.default_authority_mode: trusted` and names no profile
  keeps 0.24.0's join auto-admit (registration still joins automatically, and `bh hq authority
  join` still admits), even though its profile resolves to the default `verified`. Naming a
  profile opts the fleet into that profile's rule.
- **The attestation count** is kept by no reader. It is advanced where each beat lands: the
  heartbeat publisher computes the new beat's streak from the beat it replaces (it continues
  only when the sequence advances and the new beat lands within the previous beat's TTL) and
  records it as an `Attestation-Streak: <n>` trailer in the signed heartbeat commit. Eligibility
  reads that streak from the latest beat, counted only when that beat verifies, is fresh and is
  not a candidate's, so every reader computes the same answer however rarely it reads: a frame
  read once after three good beats is admitted. The trailer sits inside the frame's SSH
  signature, and readers that predate it ignore it. *Trust delta:* HQ keeps only the latest
  beat, so the gaps behind the streak are the frame's own signed claim, checked by its
  publisher against the beat it replaced. *Limit:* the SQL session and inbox carriers keep
  only the latest renewal and record no streak, so `attested` admission fails closed there
  until they carry one.
- **Doctor.** `bh doctor` prints the effective rule under the trust profile line, for example
  `admission: operator-granted: an operator grant admits (...) (hq.admission_policy: manual)`.

**Per-knob overrides.** A host may override one knob in its own `host.yaml`:
`hq.placement_mode` (`director` | `self`), `hive.write_policy` (`fenced` | `forward` | `open`)
and `hq.tenure` (seconds). An override may only require **more** trust than the profile. One
that would loosen a knob is refused, the knob keeps the profile's value, and the refusal names
the profile. The write policy also has a fleet default and a per-hive override
([below](#write-policies)).

### Write policies {#write-policies}

What a host that is not a hive's writer may do with bead writes (`bh-sxhnq`; ADR section 4).

| Policy | Off the primary | Mechanism |
|---|---|---|
| `fenced` | nothing | only the writer frame (or the lease holder on a legacy hive) writes |
| `forward` | every write | bh's bd points at the primary's hive server through a per-frame, address-pinned TLS login ([forward write path](FORWARD-WRITE-PATH.md)); the primary's guard decides, after this frame's own eligibility for the capability (never the hive lease) |
| `open` | comments, labels, notes, status, dependencies, claims, close | never forwards: the write lands on the replica's own data and is published only to `refs/dolt/frame/<id>`; the writer merges it |

**Resolution.** The trust profile supplies the default: `open` for `open`, `forward` for
`trusted`, `verified` and `attested`. The fleet layer comes next: a hive's own
`managed_repos[].hive.write_policy`, else the fleet default `hive.write_policy`. It is honoured
as-is when the fleet runs `trusted` authority (unsigned content is honoured there) and may
otherwise only require more trust than the profile. Last, a `hive.write_policy` in the host's
own `host.yaml` may only require more trust again. A `forward` result for a hive with no
forwarder configured on this host (no forward marker, no `host.forward` endpoint) is `fenced`.

**`open` never forwards.** A hive's forward marker and `host.forward` are ignored for it, and
`bh hive forward point` refuses, naming the profile. On a host that is not the writer:

- `author` and `claim` writes pass the guard on this frame's own replica; `publish` (`submit`,
  `merge`, a direct `dolt push`) and `execute` stay with the writer. This frame's eligibility for
  the capability still applies (`bh-sfp9o.6`): a cordoned or unadmitted frame is refused, naming
  the failed predicate, and `claim` keeps every predicate unless the profile narrows it. The
  `bh bd` passthrough asks that eligibility only, never the hive lease, so a non-writer authors
  and claims on its own replica there. `bh work`'s own open allow and its in-process claim
  recheck still ask the hive lease as well, so on a frame that does not hold it those verbs are
  refused (`current_hive_lease_holder`) for now, unless the hive runs shared integration.
  With [`work.integration.mode: shared`](CONFIGURATION.md#work-integration-mode) (opt-in, per
  hive) a non-writer frame also holds `execute` and `publish`, so `bh work next`, `loop`,
  `submit`, `merge` and `finish` pass the guard (`bh work check` asks no capability), each
  warning once with the accepted merge risk. Under `shared`, `bh work`'s open allow and its
  in-process rechecks (a claim, `next`'s claim, the loop's lease renewal) ask this frame's
  eligibility only, never a hive lease held by another frame, for every capability the frame
  holds; a hive with no lease at all still refuses. `publish` off the writer covers those git
  verbs only: a direct `bd dolt push` and the intake outbox stay with the writer (a merge off the
  writer drafts no intake merge milestone), and `push_state` publishes only to
  `refs/dolt/frame/<id>`. Under any other policy
  the key is inert (`bh doctor` and `bh hq why` say so). `merge` and `finish` then publish the
  integration branch with a lease push onto the freshly fetched tip, retrying a lost race up to
  `work.integration.max_retries` ([the shared land](CONFIGURATION.md#work-integration-shared-land));
  see the
  [2026-12-05 amendment](design/hq-trust-profiles-and-capabilities-adr.md#amendment-2026-12-05-shared-integration-for-open-hives).
- bh runs bd against the replica's own data. On a cut-over hive the replica's node-local
  `bh_local_ident` is switched to `role = 'branch'`, which the in-data guard accepts on its own
  `main`, and back to `replica` when the hive leaves `open`.
- Only the operations above run. Child create (`<epic>.N`) is refused until
  [gastownhall/beads#4796](https://github.com/gastownhall/beads/issues/4796) gives
  frame-scoped child ids, because two replicas would allocate the same id and the merge would
  silently drop one bead; no profile or override lifts this. Top-level create is refused too:
  the `bh-xwy5x` decision found that bd's hash ids merge cleanly across replicas (GO, with
  conditions, [decision record](design/bh-xwy5x-open-top-level-create-decision.md)), but the
  engine's refusal has not been lifted yet, and its message still points at `bh-xwy5x`.
- A managed state push (`bh hive sync remotes --push`, the work verbs' pushes) commits and publishes
  the replica's `main` only to `refs/dolt/frame/<id>`, through a Dolt remote `frame-<id>` on
  the same Git remote with its own data ref. The hive's `main` is never pushed; the writer
  merges the ref (see "Merging frame refs" below).

The operator guide, the accepted merge risk and the rollout runbook for enabling `open` plus
`shared` on a hive are in [MULTI-WRITER.md](MULTI-WRITER.md).

**Merging frame refs** (`bh-sfp9o.5`). The writer merges each
`refs/dolt/frame/<id>` into its local `main` and never passes `--strategy`, because
`bd vc merge --strategy` resolves a conflict by silently dropping the losing side (a whole bead,
or one frame's claim). The operator verb is hidden, like the fence and forward verbs:

```sh
bh hive frames status  <hive>                       # recorded outcome per frame ref (any host)
bh hive frames merge   <hive> [--frame <id>]        # on the writer: merge every published ref
bh hive frames resolve <hive> --frame <id> --bead <bead> --take main|frame
```

- Each merge previews its conflicts first. A clean ref lands as one `--no-ff` merge commit,
  `bh: merge frame/<id> …`, made in one SQL session that re-stamps the frame's write marks at
  the live epoch (the subject the fence audit sanctions). A merge that does not land as exactly
  that commit is rolled back to the pre-merge `main`.
- A row the frame and `main` both changed in different cells (the frame linked commits, the
  writer re-prioritised the bead) is not a conflict: it takes the frame's cells, keeps `main`'s
  and the later `updated_at`, and is listed under `cell_merged` (bh-vx6qni.4). Only the
  bookkeeping cells every bd write moves (`updated_at`, `row_lock`) may differ on both sides.
- A ref with any other conflict is held unmerged, and its rows are recorded: the table, the
  bead, and both sides' values for the columns that differ. Two frames claiming one bead is
  reported as a **double claim** naming both holders. A held ref never stops the other frames'
  refs, and no verb waits on it.
- `resolve` takes `main`'s side (keep main's rows) or the frame's side for one recorded bead;
  without `--take` it is refused, so nothing is resolved by default. Once every recorded bead of
  that frame has a side, the merge completes with those sides; until then the sides are kept
  and re-applied on the next merge.
- An id collision (`main` and the frame each created a different bead under one id) is held
  and never resolved by taking a side, because either side drops a bead: `resolve` refuses
  `main` and `frame` alike and names both beads. Re-create the frame's bead under a new id on
  that frame, remove the colliding id there and publish again (`bh-xwy5x` decision).
- bd's clone-local `metadata.clone_id` (every clone writes its own, so every frame ref after
  the first conflicts on it) is frame-local: the writer keeps its own value and the outcome
  says so.
- Outcomes are recorded per hive and frame in `$BH_HOME/state/frame-merge.json`. `bh doctor`
  lists them in its `# Write policy` section (`write_policy.frame_merges` in `--json`; `warn`
  while a ref is held), and `bh hq why <hive>` names a held ref per frame in its `write_policy`
  layer without refusing. The `hive.sync` loop (`bh-midl0`) calls the same merge
  (`frame_merge.after_pull`) when auto-pull runs on the writer.
- The merge lands on the writer's local `main`; the writer's managed push publishes it.

**The accepted risk.** An `open` hive with `work.integration.mode: shared` accepts textual and
semantic merge conflicts, lost push races and double claims between frames (a double claim is
warned at claim time where visible and reported by the frame-ref merge, never refused). Keep
concurrent beads on separate modules with `path:` and `component:` labels; the claim-time overlap
warning maps them to modules through the module inventory, built in process from the main clone
and cached under `.bh/generated/`. See
[MULTI-WRITER.md](MULTI-WRITER.md#the-accepted-risk).

**Readiness warning.** Every non-primary write under `open` prints exactly one warning per
command, naming the hive and its writer frame and saying that under the `trusted` profile and
above the write would be forwarded to that writer. Each is also counted as an event
(`$BH_HOME/state/write-policy-readiness.jsonl`). `hive.readiness_warning: off` (fleet default or
per hive) silences the console line; the event is counted either way, and the warning never
refuses.

**Doctor.** `bh doctor` has a `# Write policy` section: the effective policy per hive and where
it came from, the readiness warnings per hive over `hive.readiness_window` (default 7 days),
refused overrides, and, under every profile that forwards, any `host.forward.endpoints` login
that is not a per-frame login pinned by TLS to the primary's address. `--json` carries it as
`write_policy`.

`bh hq why <hive>` reports a refused override in its `profile` layer (never as the refusing
layer: the write runs under the profile), naming the knob, the profile and the signed command
that applies the looser value, `bh hq authority profile-<name> --operator-key <key> --confirm`.

**Doctor.** `bh doctor` prints the effective profile and every override on one line, for
example `profile trusted; placement overridden to director (hq.placement_mode, host.yaml)`,
and the effective admission rule below it. Under `open` it also prints that this is the
single-operator lab posture.

### Self-placement {#self-placement}

Under `open` and `trusted` a frame places itself with `bh host lease adopt <hive>` on a hive
with no live writer session: one command seeds a never-placed record, CASes placement at the
revision it read and runs the fence bump, with no director credential and no expected revision.
A live writer is refused, naming the holder, when its tenure ends and when failover would fire;
under `trusted` the refusal also prints the director command, `bh hq placement place`, and under
`open` there is no director fallback. Under `verified` and `attested` the adopt refuses
self-placement and prints the director command. A fleet that names no profile (and sets no
`hq.placement_mode`) keeps the adopt's pre-profile behaviour. Details:
[placement runbook, section 8](design/hq-placement-runbook.md#8-self-placement-under-the-trust-profiles).

### Elected-tenure cache {#tenure-cache}

The host daemon keeps a verified snapshot of the HQ configuration and the per-capability
`author` / `claim` decisions for every hive registered on this host (the registry's hives, not
only those it is placed on), and refreshes them every
`hq.tenure_refresh` (default a quarter of the shorter of `failover_after` and the tenure) and
after each successful heartbeat; a command never refreshes synchronously. A command reads the
cache instead of HQ, keeps working while HQ is unreachable until the tenure lapses (one warning
per hour), and after the lapse continues only `author` / `claim` under `open` and `trusted`. With
no current record (fresh host, daemon down) it reads HQ once and seeds it. The placement CAS,
state pushes, authority writes and fleet-config publications always read HQ. `claim` under
`verified` and `attested`, like `execute` and `publish` everywhere, reads HQ live on every
command; under `verified` the cached decision serves it only while HQ is unreachable, within
tenure. Under `attested` every capability reads live and there is no offline grace.

"Unreachable" means what it means for [`bh hq bd`](#hq-bd): no server was reached (refused,
timed-out or unroutable connection, a name that does not resolve or whose lookup times out), or
one accepted the connection and never sent its greeting. A failed login, an unknown database, a
certificate error, a server refusal and anything lost or unanswered after the greeting all refuse,
and the cache is not used. An incomplete greeting counts as no greeting; a tunnel or proxy that
accepts and closes while HQ is down gives a refusal. A login or other request HQ judged is not
retried (a server that is only busy or shutting down is).

**After a refusal.** Most `bh` commands cannot load the configuration, `bh doctor` and `bh config
set` among them. `bh --help` and `bh config path` work, and `bh config get <key>` still answers a
key set in this host's own `config.yaml`. Edit that file (`bh config path` prints it): under
`hq.sql.reader` check `host`, `port`, `database`, `user`, `ca_file`, `server_name` and
`credential`, then check that the credential resolves, which prints no secret, with the three
values from `credential`: `fnox --config <config_path> --profile <profile> --if-missing error get
<key> > /dev/null && echo credential found`. Only HQ can say whether it is the right password:
change it where it is stored, then run the command again. Turning the cache off does not help: HQ
has to accept the read either way.

**When it is on.** The cache is off for a host that has never learned a trust profile, so a
fleet that names none keeps one HQ read per command, with its bounded retry and hive-local
degrade. It turns on once this host has learned an explicit `hq.trust_profile`, or with
`hq.tenure_cache: true`; `hq.tenure_cache: false` turns it off. `BH_HQ_TENURE_CACHE=on` or `=off`
outranks the key. It is never used on `hq.route: api` (the cache keys on the SQL reader binding,
and an api host reads through hq-service). See `hq.tenure_cache`, `hq.tenure` and
`hq.tenure_refresh` in [CONFIGURATION](CONFIGURATION.md).

### Cross-process config cache {#config-cache}

Every `bh` command used to read and verify the committed fleet config from HQ, about 2 to 4 s of a
`bh bd show` that `bd` answers in 0.4 s (bh-qrsec), whenever the elected-tenure cache above is off.
Now a command that read and verified the snapshot live (document hashes, publication witness,
restore floor and, on `hq.route: api`, the signed-authority binding) leaves the effective config
it derived for the next command on the host (bh-jnx6ag). It is one owner-only file per HOST layer
and installed code under `$BH_HOME/state/hq-effective-config/`, written atomically.

It is used only in `trusted` authority mode, the mode in which a cached verified snapshot may
already stand in for a live read (the hive-local degrade, bh-kjxe9) and no operator signature is
verified. A `signed` host keeps one live, signature-verified read per command and an outage is
still an error there.

A later command serves it, with no HQ connection, only while all of these still hold:

- the file is a regular file (not a symlink) owned by this user with no group or world bits,
  checked on the opened file itself, it parses, and its payload digest matches;
- the HOST file, the installed code, the HQ route and the resolved authority mode are the ones it
  was derived under (no entry is ever served under `signed`);
- the restore floor (`hq.sql.floor_path`, or `hq.api.floor_path`) is the same owner-only file with
  the same bytes, so a newer verified revision or a raised floor on this host misses;
- the clock is inside the snapshot's own validity, which is `hq.sql.cache_ttl` (default 30 s, at
  most 300 s) on the SQL route and the service's validity on the api route.

Anything else is a miss. The command then does the full live read with every check, as before, and
writes what it read (which file: see below). A snapshot that a cache served (the elected-tenure
record or the degraded hive-local fallback) never seeds an entry. Fleet transactions never read or
write it, and a publish or config write on this host drops every entry. A revision published from
another host is learned when the validity ends. A read that moved the restore floor seeds nothing;
the next read on the settled floor does. While an entry is still valid a command does not contact
HQ, so it also keeps working through a short HQ outage, for at most that validity. An api host
without `hq.api.floor_path` has no restore floor to key on and keeps one live read per command.

Only a `bh` command still in its startup writes the entry, because only it can record the
[`nudges` count](#config-cache-schema-2). Every other process (`heartbeat_sender` beat, renew
and conformance, also through `bh _service`; `bh-host-daemon`; `bh-mcp`; the frame bridge; any
other module or library use; a command after its startup) writes a second file,
`service-<name>`, which a command in startup and a native reader never open. Such a process
reads whichever of the two was read from HQ last, under the same checks, so services make no
more live reads than with one file. A command that follows only a service's read reads HQ once
itself. A publish or config write on this host drops both.

The entry holds the merged effective config that `config.load()` returns, so only that read is
served from it. A command that reads the fleet layer on its own through `config.load_fleet()`
(the fleet-scope config editors, the managed-repo registry, write policy) still does one live
verified read of the committed snapshot per process, as before.

A byte-identical HOST file is also schema-checked once per installed code instead of once per
command. `BH_HQ_CONFIG_CACHE=off` turns both off.

#### Remembered validation passes {#config-validation-passes}

A read that misses the cache still asks HQ for everything, but in `trusted` authority mode it does
not validate the same bytes twice (bh-kynhns). Under `$BH_HOME/state/hq-config-verdicts/` (owner-only,
SHA-256 digests and source names, no config values) a `bh` process records that a check passed:

- each committed document's own syntax, schema and secret checks, keyed by the exact ordered paths
  and contents;
- settings validation of the fleet mapping and of the merged mapping, keyed by exactly what the
  validator was handed.

A record counts only for the same installed code and `HOME`, and only while every `beadhive`
module that was loaded when it was written has the same content. A process neither uses nor writes
a record once one of those files, or its installed distributions, changed after it started, so code
replaced underneath a running process cannot vouch for the new code. A check that warned is not
stored, so every process gives the warning. Only a pass is stored. Still run
on every read: the connection and identity checks, the head, document hashes, the publication
digest and witness, the restore floor, the partition and cross-document checks and the fleet-only
HOST override refusal. Publication, seeding and repair always validate. A missing, damaged,
oversized, foreign or group-accessible record means full validation, never an error. A `signed`
host, and `BH_HQ_CONFIG_CACHE=off`, neither read nor write one.

#### Keeping the entry young {#keeping-the-entry-young}

An entry lasts `hq.sql.cache_ttl`, so the first command after a pause reads HQ again and the native
front end cannot answer it. A host that runs the daemon can set
`host.daemon.config_refresh.enabled: true` (default `false`, read from the daemon's own host
config). The daemon then starts a short `bh` child 5 seconds before the entry runs out, or twice as long as the
last child took if that is more. The
child is a command startup that reads HQ live and writes the entry. No command uses an older config
than without it: the entry's validity and every reader rule stay as above.

- Set the key only once the release that knows it is confirmed on the host, and remove it before a
  rollback: an older version refuses the key, and with it in a host config every `bh` command fails.
- The repository's `deploy/systemd/beadhive-host.service` cannot run the child (`ProtectHome=true`,
  `ProtectSystem=strict`).
- With `hq.sql.cache_ttl` under 15 seconds there is no room to read ahead, and the child does
  nothing.
- The child gets an explicit list of environment variables (`HOME`, `USER`, `LOGNAME`, `PATH`,
  the locale, `TZ`, `TMPDIR`) and none of the daemon's `BH_*` variables, so it reads the login user's host config and
  the native front end accepts what it writes. A login shell that sets `BH_HOME` or `BH_CONFIG` to
  another place gains nothing. The child is not counted as a user command by telemetry or the
  native front end's counter.
- A publication or config write on this host still drops every entry, and a refresh that read
  before it writes nothing.
- One child at a time, with a 30 second limit. A failed read leaves the old entry to expire and
  commands behave as without the daemon; tries back off to one every 5 minutes, and only the change
  to failing and back is logged, with one word for why.
- No HQ, signed mode, `hq.route: api`, `BH_HQ_CONFIG_CACHE=off` and the elected-tenure cache: the
  child reads nothing and is tried again every 5 minutes.

#### Schema 2: the fields a native reader re-checks {#config-cache-schema-2}

From bh-dxg2hd the entry is schema 2. Besides Python's own fields it records what a native `bh`
command needs to answer from the entry without starting Python (M4 tier 1, option (b) of
[the native fleet options spike](spikes/bh-bevbqq-native-fleet-options.md)). The exact contract
is `SHARED_EFFECTIVE_SCHEMA_DOC` in `src/beadhive/config_store.py`. A native reader runs only
behind the native startup environment gate (`Env::startup_doubt` in
`crates/beadhive/src/native/env.rs`), which hands the invocation to Python on any `WS_*`
variable, any `BH_*` name other than the exact spellings it allows, any `PYTHON*` variable,
shell completion or a variable set twice; the rules below are in addition to that gate, never a
replacement for it. The native fields are:

- `host_path`, the HOST file the writer read (as `config_path()` resolved it), and
  `host_sha256`, the digest of its bytes (stricter than the parsed mapping). A native reader
  digests that named path and never resolves the HOST file from the environment itself; a
  relative path (a relative `BH_CONFIG`) makes the entry `stale`;
- `env_sha256`, the digest of the variables that select the files, resolve the route and the
  authority mode, or turn reuse off: `BH_HOME`, `WS_HOME`, `BH_CONFIG`, `WS_CONFIG`, `BH_HQ`,
  `WS_HQ`, `HOME`, `BH_HQ_ROUTE`, `BH_HQ_AUTHORITY_MODE`, `BH_HQ_AUTHORITY_ENFORCE`,
  `BH_HQ_OPERATOR_SETTINGS` and `BH_HQ_CONFIG_CACHE` (an entry written under
  `BH_HQ_AUTHORITY_MODE=trusted` never matches a reader without it). It covers the operator
  settings file's path, not its content, so an entry written under that file is `stale`;
- `inputs`, the digest (or absence) of each learned fleet state file: the authority mode, the
  trust profile and the admission policy;
- `editable`, whether the payload runs from a checkout rather than an installed distribution;
- `stderr`, the authority banner startup prints, and only that: the reader handles the
  unpublished-state line and the pending `~/.ws` home migration itself (it refuses when
  `BH_HOME` and `WS_HOME` are each unset or empty while `~/.ws` is a directory), the setup gate
  (for a verb other than `setup`, `config`, `doctor`, `harness` and `dep` it refuses unless
  `<home>/setup-state.json` is a JSON object whose `setup` is `true`) and telemetry (it refuses
  unless the payload's `otel.enabled` is absent, `false` or `null`);
- `nudges`, the count of config diagnostics the writing process emitted through its CLI
  root's startup: `null` (a miss) until that root records the true count, `0` included, as its
  last step, after the diagnostics, telemetry start-up and the setup gate. The
  count depends on argv: with `--help`, `-h` or `--dry-run` anywhere in argv, or for shell
  completion, the root skips those diagnostics and records nothing, so the entry stays `null`;
- `stale`, set when a native input moved between the digests taken before the live read and
  after it, when the HOST bytes no longer parse to the mapping the payload came from, or when
  an operator settings file (a non-empty `BH_HQ_OPERATOR_SETTINGS`, or an operator verb's
  `--operator-settings`) resolved the authority mode: that file's `hq.authority_mode` sets the
  mode, and no digest a reader re-checks carries it; or when the writer's environment held
  another spelling of a name the reader takes exact-case only (below).

Python's reader ignores the native fields. `config_paths.Env` is a pydantic-settings model that
ignores empty values and matches names case-insensitively: Python honours `bh_home`,
`Bh_Config` or `ws_config` as the home or the HOST file (with both `BH_HOME` and `bh_home` set,
whichever the process environment lists last), and prints no deprecation warning for a
lower-case `ws_*`, while `env_sha256` hashes the exact upper-case names only. So a native
reader refuses outright, reading no entry, when any variable is set (to any value, empty
included) under a spelling other than the exact upper-case one of: every alias of
`config_paths.Env`, which are `BH_HOME`, `WS_HOME`, `BH_CONFIG`, `WS_CONFIG`, `BH_HUB`,
`WS_HUB`, `BH_HQ`, `WS_HQ`, `BH_CACHE`, `WS_CACHE`, `BH_WORKTREES`, `WS_WORKTREES`,
`BH_DEBUG`, `WS_DEBUG`, `BH_BD_PASS_ENABLED`, `WS_BD_PASS_ENABLED`, `BH_GIT_PASS_ENABLED`,
`WS_GIT_PASS_ENABLED`, `BH_SKIP_SETUP_CHECK`, `WS_SKIP_SETUP_CHECK`, `BH_IMAGE_MANIFEST`,
`BH_PLUGIN_DIR`, `BH_OPENCODE_SKILLS_HOME`, `BH_CLAUDE_HOME`, `BH_CODEX_HOME`, `BH_HARNESS`,
`BH_ROLE`, `WS_ROLE`, `BH_DEV`, `WS_DEV`, `BH_CREW`, `WS_CREW`, `BH_GENAI_MODEL`,
`WS_GENAI_MODEL`, `BH_GENAI_SYSTEM`, `WS_GENAI_SYSTEM`, `BH_OBSERVALOOP_PROFILE` and
`WS_OBSERVALOOP_PROFILE`; and every digested `BH_*` name, `BH_HQ_ROUTE`,
`BH_HQ_AUTHORITY_MODE`, `BH_HQ_AUTHORITY_ENFORCE`, `BH_HQ_OPERATOR_SETTINGS` and
`BH_HQ_CONFIG_CACHE` (`SHARED_EFFECTIVE_EXACT_CASE_ENV`; names compare after Python's
`str.lower`, as pydantic-settings does). `HOME` is read exact-case, by `os.path.expanduser`.

Like `config_paths.Env`, a native reader treats a variable set to the empty string as unset
wherever it reads a value: the home that holds the entries is the first non-empty `BH_HOME` or
`WS_HOME`, else `~/.beadhive`, with `~` expanded as Python's `os.path.expanduser` does (`$HOME`
whenever it is set, even when empty; the passwd home only when `HOME` is unset). It reads
values only for that directory, the cache switch, the legacy aliases and the `~/.ws` rule;
`env_sha256` hashes the raw values, empty or not, and every other path comes from the entry. A
native reader also refuses outright when `BH_HQ_CONFIG_CACHE` is off (stripped and
case-insensitive `0`, `off`, `false` or `no`), as Python then reads live, and when any legacy
`WS_*` alias of `config_paths.Env`, compared case-insensitively, is set to a non-empty value:
`WS_HOME`, `WS_CONFIG`, `WS_HUB`, `WS_HQ`, `WS_CACHE`, `WS_WORKTREES`, `WS_DEBUG`,
`WS_BD_PASS_ENABLED`, `WS_GIT_PASS_ENABLED`, `WS_SKIP_SETUP_CHECK`, `WS_ROLE`, `WS_DEV`,
`WS_CREW`, `WS_GENAI_MODEL`, `WS_GENAI_SYSTEM` and `WS_OBSERVALOOP_PROFILE`
(`SHARED_EFFECTIVE_REFUSING_ENV`, derived from `config_paths.Env`). Python prints a deprecation
warning for each wherever its field is first read, which no entry can predict. It refuses, too,
when a per-worktree telemetry overlay (`.bh/observability/otel.env` or the legacy
`.bh/otel.env`) exists in the working directory or any directory above it: inside a managed
worktree Python's startup loads that file into its own environment before the setup gate and
every later read, and its content is in no digest. Otherwise it answers only from an owner-only
entry in an owner-only (`0700`) directory that is not stale, records `0` nudges, is on the route
the payload's `hq` section selects (`api` or `sql`; on `sql` its floor is `hq.sql.floor_path` and
names the entry's revision, [NATIVE.md](NATIVE.md#sql-route)) and matches every digest now. As before,
`signed` mode writes and reads no
entry, an input of Python's own key that moves under the read writes no entry, and a prune
or drop removes the whole file. The per-code HOST verdict file (`host-*.json`) stays schema 1.

What each native op reads of the merged payload, how every row of the spike's section 6 behaves
on both sides, the residuals still open and the procedure for measuring the factory's real hit
rate and per-call hit cost are in [NATIVE.md](NATIVE.md).

### Batch bead sync {#hive-sync}

`hive.sync.*` (`bh-midl0`; fleet default, per-hive override) gives the host daemon a sync loop.
With the defaults nothing changes: `auto_commit` is `on`, and `auto_push.enabled` and
`auto_pull.enabled` are `false`. Each setting below is opt-in:

- `auto_commit: batch` (default `on`) keeps bh's local bd writes in the working set until the
  next flush (bh runs bd with `BD_DOLT_AUTO_COMMIT=batch`; no tracked `.beads/config.yaml` is
  rewritten).
- `auto_push.enabled: true` (default `false`) pushes on `auto_push.interval` (default `5m`)
  while anything is pending, and at once after `auto_push.max_pending` commits (default 50),
  backing off within `auto_push.retry_backoff` (default `30s..10m`). Only the writer pushes
  `main`; a replica under `open` publishes only its `refs/dolt/frame/<id>`, and any other
  non-writer records a `skipped` outcome.
- `auto_pull.enabled: true` (default `false`) pulls on `auto_pull.interval` (default `15m`);
  on the writer under `open` it runs the [frame-ref merge](#write-policies) instead.
- `durable_verbs` (default `[submit, finish]`; `submit` and `finish` are required, `close` may be
  added). Under the durability contract amended 2026-12-14 (DECISION `bh-8v5mxc`), a durable verb
  returns once its state is committed locally, its work backup is pushed (partitioning ADR
  condition 18's ordering, unchanged) and a flush is requested; it is published when the pusher's
  next push lands. `submit` and `finish` request an immediate flush. The single pusher is
  `hive.sync.single_pusher` (`bh-kptl2v`), opt-in and off by default; while it is off they keep
  today's best-effort push. With it on, the daemon pushes on `auto_push.interval` (`10m` when
  unset), early after `max_pending` commits and at once for a flush; `bh hive flush --wait`,
  `bh hive sync --push`, `just push` / `just release`, host retire and `bh host lease release`
  wait for that push. See [BEADS-SYNC](BEADS-SYNC.md).
  `bh work close --await-sync` waits for the daemon's flush that publishes the close.
  Details: [CONFIGURATION](CONFIGURATION.md), `hive.sync.durable_verbs`.

A failed background push never blocks a verb. Every outcome is typed and kept in
`$BH_HOME/state/hive-sync.json`; `bh doctor` shows pending commits, the last push, the last error
and the next retry per hive. All keys: [CONFIGURATION](CONFIGURATION.md). The intervals are
provisional until the push-cadence spike `bh-infra-b7at` reports.

### Migrating to trust profiles {#trust-profile-migration}

- **`host.role` to `host.roles`.** No migration: a manifest with only `host.role` reads as a
  one-element set. Record several roles with `bh host init --role operator,executor`
  ([Host roles](FRAME-FLEET-MEMBERSHIP.md#host-roles)).
- **`hq.default_authority_mode` to the profile column.** The authority mode is now the first
  column of the trust profile, and nothing needs rewriting. A fleet that names no profile runs
  `verified` with its own mode: `signed`, or `trusted` (with 0.24.0's join auto-admit) where it
  set `hq.default_authority_mode: trusted`. An explicit `hq.default_authority_mode` keeps
  overriding the profile's authority column. Name a profile with
  `bh hq authority profile-<name> --confirm` to adopt its admission, placement, write-policy and
  tenure knobs together.

The design record, accepted, is
[HQ trust profiles, composable host capabilities, elected tenure and batch bead sync](design/hq-trust-profiles-and-capabilities-adr.md).

## `bh hq why` — which layer refused a write {#hq-why}

Every refused write (`guard_capability` / `guard_primary`) ends with a pointer to
`bh hq why <hive>`. It is read-only: it walks the layers that decide a write from this host, in
order, and prints the first that refuses with the one command to run next.

| Layer | Refuses with | Next command, for example |
|---|---|---|
| `config` | config unavailable: the snapshot did not load, or the hive is not registered | `bh doctor`, `bh hive list` |
| `write_policy` | an explicit `fenced` override on a host that is not the writer; under `open` an `author` or `claim` write from a non-writer is **decided** here (it lands on the replica) | `bh config unset hive.write_policy` |
| `forward` | forwarding to the primary is refused (forwarded checkouts only) | `bh hive forward point <hive>` |
| `capability` | capability `<name>` refused by predicate `<p>` (bh-b3ebg's per-capability decision) | per predicate, e.g. `bh host resume plan <frame>` for `not_cordoned` |
| `placement` | not placed: names the holder and the cause (held, expired, released, none); under a self-placing trust profile, whether this frame may place itself | `bh host lease adopt <hive>` (self-placement), `bh host adopt <hive>`, or `bh hq placement show <hive>` |
| `fence` | the in-data writer fence names another frame (cut-over hives only) | `bh host adopt <hive>` |
| `tenure` | HQ unreachable and the elected-tenure cache's tenure lapsed for this capability (`publish` and `place` always; `author` / `claim` outside `open` and `trusted`) | `bh doctor` |

`--capability` (`-c`) picks `author`, `claim`, `execute` or `publish` (the default). `--json`
emits the same decision structurally: `allowed`, `layer`, `code`, `summary`, `command`,
`detail`, and every layer walked. It exits 1 when a layer refuses, and `--help` reads neither
config nor HQ. Later layers (frame-ref merge conflicts, trust-profile overrides) ship as
`hq_why_layer_<name>` provider modules and slot into the walk by order.

## Partial degradation: reclaim space before restoring HQ {#hq-partial-degradation}

When memory or tmpfs pressure makes HQ SQL unavailable, HQ-backed commands fail with
`SqlConfigUnavailable: verified HQ config connection unavailable` — including `bh worktree rm` and
`bh worktree prune`, the very commands that would free the space. (Since bh-ofszz a SQL-HQ host
with the elected-tenure cache on first serves its cached snapshot within tenure, retries a
transient reader failure with bounded backoff, and names the reader endpoint and the attempts
when it does fail; see `hq.tenure_cache` in [CONFIGURATION](CONFIGURATION.md).) The **first-line procedure**
is the HQ-independent, fail-closed reclaimer:

```sh
bh worktree local-reclaim --dry-run   # what is provably safe to remove, and how much
bh worktree local-reclaim --json      # remove it; reports tmpfs usage before/after
```

It reads only local Git and process state (never HQ or runtime config, not even for `--help`)
and removes only clean, unlocked, unused, provably landed worktrees; everything else is kept and
reported. Once HQ is back, finish with the full classifier (`bh worktree prune`). Details:
[WORKTREES.md](WORKTREES.md#partial-degradation-bh-worktree-local-reclaim-first-line-procedure).

### Transient config-read outages: retry, then the cached snapshot {#config-read-retry}

On `dolt-server` HQ every `bh` command reads and verifies the committed config snapshot. A read
that cannot reach the reader, or that fails mid-read, is retried up to 3 times in total. The
waits are 0.25 s and then 0.5 s, and a retry never runs past the caller's deadline. A
verification refusal (rollback, fork, schema, identity or digest) is never retried. If every
attempt fails, the error names the reader endpoint and the outcome, but never the account
(bh-kjxe9):

```text
SqlConfigUnavailable: verified HQ config connection unavailable (reader 10.10.10.120:3308; failed 3 of 3 attempts)
```

Each verified read also leaves an owner-only (`0600`) copy of the snapshot next to the config
restore floor (`<hq.sql.floor_path>.snapshot`). A command whose config reads only feed
hive-local work may then fall back to that copy, but only when all of the following hold:

- the command is the `bh bd` passthrough, such as `bh bd update` or `bh bd close`;
- the frame's authority mode is **trusted**. Signed mode always fails closed, and its error ends
  `no cached fallback in signed authority mode`;
- the copy was verified within `hq.sql.cache_ttl` seconds (default 30, at most 300);
- the local restore floor still names the copy's exact head. Once any reader has verified a
  newer head, the copy is refused, so the fallback can never serve a revision below the floor;
- the copy is still owner-only and its document digest matches.

A fallback prints one warning per command, naming the reader, the snapshot head and the
snapshot's age. Later reads in the same command reuse the copy and do not retry HQ again. When
the fallback is refused, the error says why, for example
`no cached fallback: cached snapshot older than hq.sql.cache_ttl (30s)`. Authority-sensitive
reads (`bh work` verbs, placement, publication, grants, and fleet-config transactions) never use
the copy.

## See also

- [HUB](HUB.md) — the derived per-host cross-hive aggregate, and its contract.
- [CONFIGURATION — Fleet + host config](CONFIGURATION.md#fleet-host) — how `fleet.yaml` merges
  with a host's own config, the override allowlist, `--scope`, and the flat-config migration.
- [MULTI-WRITER](MULTI-WRITER.md) — opting a hive into `open` plus shared integration: the accepted
  merge risk, keeping concurrent beads on separate modules, the rollout runbook and rollback.
- [CONTROL-PLANE](CONTROL-PLANE.md) — `bh hub intake`, the fleet-wide untriaged-intake inbox.
- [HQ lifecycle port](design/hq-lifecycle-port.md) — every place bh opens the HQ SQL server,
  and the port (liveness, admission, reads, operator publication) that maps each one onto an
  hq.lifecycle.v0 route for the hq-service adapter (ADR 0005), with the routes still missing.
- [Session renew and evidence cutover runbook](design/hq-service-session-cutover-runbook.md) — the
  beadhive side of hq-service Cutover steps 5-6: flags, ordering, verification, rollback.

## Signed-mode inbox retention

> **Going.** The signed inbox and the trusted receiver that reads it are the 0.22.x liveness
> carrier. 0.23.0 replaces them on `dolt-server` HQ with [session and evidence
> rows](#session-rows) and director placement. Keep pruning the inbox while a 0.22.x reader or
> the receiver still runs (the Φ3 soak); deleting the inbox code is a later, unscheduled removal
> (ADR Decision 5).

With `hq.sql.liveness: signed` every heartbeat adds one row to the frame's own inbox table
(`hq_live_inbox_<principal>_<epoch>`). Since bh-ce886 the operator bounds that table:

```sh
bh hq authority prune-inbox --frame <frame-id>            # dry run: counts only
bh hq authority prune-inbox --frame <frame-id> --confirm  # delete
```

It runs with the `authority_writer` credential (directly or through
`BH_HQ_OPERATOR_SETTINGS`), never on a frame. Grant that account `SELECT, DELETE` on each
inbox table it should prune. Frames keep `SELECT, INSERT, UPDATE` and gain no DELETE.

**The bound.** A row is deleted only when all of these hold:

1. it is a `heartbeat` row (`registration` and `hive_lease` rows are never touched, because
   the receiver re-verifies them as prior incumbent evidence);
2. its claimed signed `renewTime` + `leaseDurationSeconds` + 30 s skew + the retention margin
   is at or before the operator's clock;
3. it is not the newest canonical heartbeat that verifies against the incarnation's granted
   key and binds to that incarnation.

Rule 2 is why the prune never removes a beat anyone still needs. A 0.22.x signed reader
counts a beat only while its age on the reader's clock is under the lease, with at most 30 s
of skew, and the receiver refuses a first observation at or past the lease. A row past rule
2 cannot make the frame eligible for either reader, whether or not its signature verifies.
Rule 3 keeps the last beat however old, because the heartbeat sender derives its next `seq`
from it in signed mode. Rows that do not parse are left and counted, so sender misbehaviour
stays visible.

With an honest sender the table therefore holds at most one row per heartbeat interval
inside lease + skew + margin, plus the newest verified beat. A frame can still INSERT junk
into its own inbox; the bound covers honest growth, which was the unbounded part.

**The margin.** Default 1 hour. Resolution order, first match wins:

1. `hq.sql.inbox_retention_s` in the operator settings file;
2. env `BH_HQ_INBOX_RETENTION`;
3. the 1 hour default.

There is no `--retention` flag yet: a new parameter on the published `hq.authority`
operation needs a wire-catalog decision. Deletes commit in batches of 500, so a large first
backlog that outruns the `authority_writer` `operation_timeout` drains over reruns. The
result reports `"complete": false` until it has. Nothing prunes on its own; schedule the
verb if you want it periodic.

## Hive placement by the director (dolt-server HQ, 0.23) {#hive-placement-by-the-director-dolt-server-hq-023}

In `dolt-server` HQ, **placement** (which frame should write a hive) is one
`hq_live_hive_leases` row per hive. Before 0.23.0 the trusted receiver wrote it from a frame's
signed proposal, and 0.22.8 let a frame resolve it from its own proposals at the hive's
`refs/bh/epoch`. In 0.23.0 the **director** writes it directly, in SQL, and the receiver is going
(ADR §1 design A, `bh-a94qw`):

- A compare-and-swap (CAS) on the row's `revision`, issued on the **director credential**: an
  account with `UPDATE` on that table and no other write right on it. Frames hold `SELECT` only.
  The director never inserts: a never-placed hive is seeded once by operator provisioning.
- Every write gets a fresh revision (`sha256(record || uuid)`, the receiver's 64-hex format). A
  lost CAS, a `1213` serialization failure or `rowcount 0` is never retried with the same
  expectation, and an unknown commit acknowledgment is read back, never re-issued.
- The row keeps the receiver's shape (`lease_json` is `{authority, lease}` with the five-field
  lease), so the receiver, 0.22.x readers and the 0.22.8 bridge all still parse it and a Φ3
  rollback to the receiver works.
- A director-written row is self-identifying (`request_sha256` is a witness over the row's own
  prefix, revision and record). That is the data switch that **retires the 0.22.8 proposal
  resolver for that hive**: `BH_HQ_SQL_HIVE_LEASE=proposal` still governs hives whose row the
  receiver wrote and no longer matters for a director-placed hive: a frame's own proposal on
  such a hive is refused before anything moves. Per hive, not per host.
- Each placement records its **cause** (`planned` for an operator `place`, `failover` only when
  the failover loop placed) in the row's `request_id` column. Only a `failover` adopt reclaims
  the dead frame's claims, and a frame that does not read the cause reclaims nothing.
- Lease expiry (the tenure) is a failover hint, never a write gate. An HQ outage blocks handoff,
  never writes.
- A past `expires_at` therefore does not free a hive under signed or session liveness, and
  `bh host adopt` does not treat it as expired (`bh-rlzab`). Its refusal says so and names what
  does: authenticated stale liveness evidence older than `host.lease.evict_after_s`, a
  quarantined or retired holder, a release, a director `place`, or `--force`. On Git HQ (no
  signed liveness) expiry is still real and a past lease is adopted without `--force`.
- `--force` re-reads placement before it compares the expectation (`bh-lnd5t`), so a forced
  adopt reaches the takeover path (logged `host_lease_forced_takeover`) instead of failing as
  "placement moved since it was read". It still loses when the fresh placement is already at
  or past the adopt's epoch (a real concurrent adopt), and the CAS still loses to any change
  after the re-read.
- **`--force` cannot help on `hq.route: api`.** hq-service decides every hive-lease request
  unforced and refuses a forced one, so bh refuses `--force` there before either remote is
  touched. The recovery on `api` is to retire or quarantine the dead holder
  (`bh host frame-retire` / `bh host quarantine`, plan then apply) and adopt again without
  `--force`: a retired or quarantined holder's lease is taken unforced.
- A **session-only** frame (session rows, no signed inbox) cannot publish its own hive-lease
  proposal, so `bh host lease release` on it refuses and names the director verb instead:
  `bh hq placement release <prefix> --expected-revision <R> --confirm` from a host whose
  operator settings carry `placement_writer`.
  Nothing in `bh setup` or `bh doctor` provisions that account: create it first, see
  [Provision the director account](design/hq-placement-runbook.md#provision-the-director-account).

The operator drives it with the `bh hq placement show|seed|place|release|check|policy` verb,
listed in `bh hq --help` and the [CLI reference](CLI.md) since `bh-vl0r3`. The step-by-step
procedure stays in the [placement runbook](design/hq-placement-runbook.md); under the `open` and
`trusted` profiles a frame can instead place itself ([Self-placement](#self-placement)). It
binds the director credential in an operator settings file (`hq.sql.placement_writer`), never in
a frame's `host.yaml`; name the file with the `BH_HQ_OPERATOR_SETTINGS` environment variable or,
from 0.23.0, `--operator-settings`. Git HQ is unchanged: placement stays the
`refs/bh/lease/<prefix>` CAS.

**Unattended failover** is a host-daemon loop, off by default
(`host.daemon.failover.enabled`). It fails a hive over only when
`min(server staleness, observed window) > failover_after`, where staleness is the age of the
frame's session row on the HQ server's own clock, and it places the successor that holds the
fewest hive primaries (then the freshest session, then the lowest frame id). A placed hive is
never moved just to rebalance, and `bh doctor` warns when primaries are lopsided beyond
`host.daemon.failover.max_primary_spread` (default 2). `failover_after` (defaults 60 min
executor, 30 min transient) and the executor floor (default 45 min) live in the
`hq_live_failover_policy` table, not on the placement row and never in `host.yaml` or fleet
config; see the runbook's section 6 and [CONFIGURATION](CONFIGURATION.md#hq-configuration-authority).
Advanced scheduling beyond this (the operator may move it to external quorum tooling such as
ZooKeeper) is deferred.

## Session and evidence rows (dolt-server HQ, 0.23) {#session-rows}

0.23 replaces the signed heartbeat on `dolt-server` HQ with two operator-provisioned,
single-row tables per frame incarnation (ADR §5, bh-owqdg). The data is the switch: a reader
uses them exactly when both tables exist for the incarnation, and reads the signed inbox (or
the receiver's observation) otherwise. There is no config key. git HQ is unchanged.

- `frame_<principal>_<epoch>_session` is liveness. The frame renews it with one `UPDATE`
  per tick (`python -m beadhive.heartbeat_sender renew`, timer `beadhive-session-renew`),
  and an operator trigger stamps `renewed_at = UTC_TIMESTAMP(6)`.
- `frame_<principal>_<epoch>_evidence` is conformance. The conformance job writes it after
  each run, and `measured_at` is server-stamped the same way.
- `hq_liveness_policy` holds the operator's `session_ttl_s` (default 300) and `evidence_ttl_s`
  (default 900), committed with the `frame_*` ignore rule. Values outside 1 s to 7 days are
  refused, never clamped.

Eligibility is one statement joining the grant, both rows, the policy and placement, keeping
the predicates `authenticated_fresh_heartbeat`, `conformance_pass`, `release_matches` and
`current_hive_lease_holder`. A claim records the admitted `renewed_at`, `measured_at` and
evidence digest. On a switched frame `BH_FRAME_HEARTBEAT` is logged as ignored.

`bh host list` on a SQL-route host judges every **other** frame that renews through hq-service
by hq-service's own liveness row (`hq_live_incarnations`, read for the frame's one registry
route AS OF the verified authority head) against `hq_live_liveness_policy`: fresh while
`renewed_at` is younger than `session_ttl_s`, with `LAST_SEEN` set from it and the age basis
`hq-service-liveness-row`. The read uses the `SELECT ON <runtime>.*` every runtime account
already holds ([privileges](#runtime-sql-privileges)) and is display only: it never admits a
write. A frame with no such row stays `authority-unavailable`, with that reason.

Provision with `beadhive.hq_sql_session_provision` as the server-local operator:
`provision_liveness_schema` once, then `provision_incarnation` per incarnation. It refuses
unless the ignore rule is committed first, creates `'<principal>'@'<frame address>'` with
`REQUIRE SSL`, and runs `check_provisioning`. That check refuses a wildcard or TLS-optional
account for the principal, extra frame write rights, a trigger that does more than stamp
time, and any hive database on the HQ server.

During Φ3 an incarnation has both tables and its inbox. The registry still names the inbox,
so 0.22.x readers and the receiver keep working, and the sender dual-writes signed beats.
An incarnation provisioned without an inbox is registered under its session table name, which
0.22.x readers refuse: provision session-only incarnations only once no 0.22.x reader remains.

### Runtime SQL privileges {#runtime-sql-privileges}

Every account that reads the signed authority also checks its durable restore floor. When
session provisioning commits a trigger pair at the same authority sequence, that check
re-verifies the commit. It reads `dolt_ignore`, `hq_liveness_policy`, `dolt_schemas` history
and `dolt_commit_ancestors`, and runs the two-argument `DOLT_DIFF_SUMMARY`. Dolt 2.3.5
authorizes that diff only with `SELECT` on **every** table of the runtime database. This
includes unrelated tables and incarnation tables that are provisioned later. Per-table
grants are therefore never enough.

The supported grants (bh-aprgo) are listed below. `<runtime>` is the runtime database and
`<config>` is the config database.

| Account | Grants |
|---|---|
| Authority writer (remote operator, `hq.sql.authority_writer`) | `SELECT ON <runtime>.*`; `UPDATE ON <runtime>.hq_authority`; `INSERT ON <runtime>.hq_principal_registry`; `INSERT ON <runtime>.hq_live_floors`; `EXECUTE ON PROCEDURE <runtime>.dolt_add` and `<runtime>.dolt_commit`; `SELECT` on `<config>.hq_config_meta`, `hq_config_documents`, `hq_config_publications` |
| Observer, director | `SELECT ON <runtime>.*`, plus their existing table-level writes and config reads |
| Frame | `SELECT ON <runtime>.*`; `SELECT, UPDATE` on its own `frame_<principal>_<epoch>_session` / `_evidence`; its inbox `SELECT, INSERT` while it has one; config reads |
| Release catalog writer (`hq.sql.release_catalog`, bh-vfrem.4) | `SELECT ON <runtime>.*`; `INSERT ON <runtime>.hq_release_catalog`; `EXECUTE ON PROCEDURE <runtime>.dolt_add` and `<runtime>.dolt_commit`. No `UPDATE`, `DELETE`, `TRIGGER`, `CREATE` or `mysql` access, and no grant option (`check_grants(role="catalog")`) |
| Server-local provisioning/apply binding | The authority writer's grants, plus `CREATE`, `TRIGGER`, `INSERT`, `SELECT ON <runtime>.* WITH GRANT OPTION`; `UPDATE ON <runtime>.* WITH GRANT OPTION`; `SELECT ON <config>.* WITH GRANT OPTION`; `CREATE USER ON *.*`; `SELECT ON mysql.*` |

`SELECT ON <runtime>.*` is read-only. It grants no write, and every frame write right is still
limited to the frame's own rows (`check_provisioning`).

The provisioning binding's `UPDATE ON <runtime>.* WITH GRANT OPTION` exists only so it can
delegate `SELECT, UPDATE` on each new frame's session and evidence tables. Those tables are
created during provisioning, so no per-table grant can be prepared for them, and Dolt refuses
the delegation without it. That refusal comes after the tables, triggers and account exist
(bh-t759y). Keep this binding server-local, like its DDL and `CREATE USER` rights.

Do not grant `TRIGGER` or `mysql` access to a remote operator or a frame. Re-validating a
provisioned session route needs both: `information_schema.triggers` lists a trigger only to a
holder of `TRIGGER`, and the account/grant checks read `mysql.user`. So `provision` and a
session-route `apply` run with the server-local binding's `--operator-settings`. The remote
binding still runs `prepare-config`, `plan` and `check` ([release-upgrade runbook](design/frame-release-upgrade-runbook.md#session-only-provisioning-on-0243)).

**Preflight.** `bh host release-upgrade prepare-config` and `plan` print a `preflight` object
for a session route. It names, per action, each missing capability and the grant that
satisfies it. It never names an account, host or secret. Reads are probed directly. Privileges
that cannot be probed without writing are read from the account's own rows in
`information_schema.user_privileges` and `schema_privileges`. `prepare-config --confirm`
refuses before the canonical release changes if the binding could not verify the floor after
provisioning. `provision` and `apply` refuse before writing if the binding lacks their
capabilities. A floor that meets the gap reports
`HQ runtime restore-floor verification denied: ... needs SELECT ON <runtime>.*`. That message
means a missing privilege, not a rollback. The floor still refuses, and no restore floor is
edited.

**Existing fleets.** As the server-local administrator, grant `SELECT ON <runtime>.*` to the
authority writer, observer, director and each existing frame account before the first session
provisioning. Since bh-aprgo, `provision` grants it to the new frame account itself.
Also grant the server-local provisioning binding `UPDATE ON <runtime>.* WITH GRANT OPTION`
if it predates 0.25.4. Without it, `provision` before 0.25.4 passed preflight and then failed
with "session provisioning unavailable", leaving the next epoch's tables, triggers and an
account with no table grants. Keep those objects. After the grant, the same reviewed `plan` and
`provision` resume them
([release-upgrade runbook](design/frame-release-upgrade-runbook.md#session-only-provisioning-on-0243)).

### Restore floors across provisioning {#restore-floor-recovery}

Every authority reader keeps a restore floor: the authority sequence and runtime head it last
verified. A head with a lower sequence is a rollback, and a head that does not descend from the
floor is a fork. Both are refused. Session provisioning commits to the runtime database without
publishing authority, so it creates a descendant with the **same** sequence. A reader accepts
such a head only if every first-parent commit since its floor is reviewed provisioning
(bh-lso8w):

- **The one-time liveness schema.** `provision_liveness_schema` adds exactly the `frame_*` row
  to `dolt_ignore` and creates `hq_liveness_policy` with one singleton row whose TTLs are in
  bounds. Before bh-lso8w a floor taken before this commit refused every later head as
  `amended authority`. It now stays connected. The same holds when a native operator run
  commits the ignore rule, the policy and the first stamp triggers together.
- **Stamp-trigger pairs.** After the liveness schema exists, a commit may only add canonical
  `frame_<principal>_<epoch>_session_stamp` / `_evidence_stamp` pairs for an unregistered,
  unauthorized incarnation. Its epoch is either an existing frame's next epoch or, for a new
  frame's first incarnation, **epoch 0** (bh-a0wem). A frame has no authority entry until it
  is first admitted, and its triggers are committed before that cutover. Epoch 0 is accepted
  only for a principal that no current or archived authority record names. Before bh-a0wem
  this commit fenced every reader, and the native operator read that republishing needs.
- **Release catalog rows.** A commit whose only diff is rows added to `hq_release_catalog`, or
  the one-time creation of that empty table ([release catalog](#release-catalog)). An edited or
  deleted catalog row refuses like any other change.

Any other same-sequence change still refuses. This includes editing an existing policy or
ignore rule, ignoring another table, touching the authority or registry, adding unrelated
tables, merges, and an edit later reverted. The refusal names where the history went wrong. It
gives no row contents:

```text
HQ runtime rollback or amended authority detected: head 3f0c9e1a2b4d keeps the authority
sequence of restore floor 9a1b2c3d4e5f and descends from it, but commit 3f0c9e1a2b4d changes
tables outside reviewed session provisioning (hq_liveness_policy); tables changed since the
floor: dolt_ignore, hq_liveness_policy. Only reviewed session provisioning may share an
authority sequence; see docs/HQ.md#restore-floor-recovery
```

Rollback and fork refusals name both heads and both sequences in the same way.

**Re-provisioning a frame at the same sequence.** Stamp-trigger provisioning is additive only.
It never removes or rewrites another incarnation's triggers. A frame re-joined with changed
authority fields (for example `config_revision` or `instance_ref`) at the same epoch gets a new
SQL principal, and its provisioning may only add that principal's pair. On 2026-11-11 a
re-provisioning commit also swapped out the earlier, never-admitted incarnation's triggers. That
head kept the restore floor's sequence, so every frame refused it and the fleet was fenced until
the authority was republished (bh-14h9r). Since then `provision_incarnation` checks the pending
`dolt_schemas` change before it writes and again before it commits. If any existing fragment would
be removed or rewritten (for example, triggers dropped with their tables), it refuses with nothing
committed, names the fragments, and points here. Either restore them and retry (re-create any
dropped incarnation table, then `CALL DOLT_CHECKOUT('dolt_schemas')`), or, if retiring them is
intended, commit the change and publish the authority again as in step 3 below.

**Recovering natively.** The floor is never edited by hand: it is the reader's proof against
replay.

1. Read the message. *Below restore floor sequence* or *does not descend* is a real rollback
   or fork. Stop and investigate the HQ server before anything else.
2. For a same-sequence refusal, the named commit and table list show what changed. Inspect it
   on the server with `SELECT * FROM DOLT_DIFF_SUMMARY('<floor>','<head>')` and
   `dolt_log`. If the change is reviewed provisioning that this `bh` predates, upgrade the
   reader. No other action is needed.
3. If the change is intended but is not provisioning (for example a corrected TTL in
   `hq_liveness_policy`), the operator publishes the authority again from the server-local
   binding. That raises the sequence above every floor. Readers then accept the new head
   because it descends from their floor.
4. If the change is not intended, revert it with a new commit, then publish again as in
   step 3. A revert alone is still refused, because every commit since the floor is checked.

**Keep the binding in step with the fleet's release floor (bh-jc6zo).** Steps 3 and 4 run the
`bh` installed beside the server-local operator binding, and that `bh` must read the current
authority state before it can republish. A binding older than the `bh` that wrote that state
cannot validate it. It refuses, naming its own version and what the state carries (a newer
runtime schema, authority carrier or envelope field), instead of the generic "unavailable":

```text
HQ authority version mismatch: the authority state was written by a newer bh than this
binding's bh 0.35.0 (it carries authority carrier beadhive/git-authority/v3; this bh
understands beadhive/git-authority/v1 and beadhive/git-authority/v2); upgrade the server-local
operator binding to at least the fleet release floor and retry
```

Upgrade the binding to at least the fleet release floor, then retry. Upgrade it together with
the fleet, before any recovery needs it.

### The signed release catalog {#release-catalog}

`hq_release_catalog` (bh-vfrem.4, [ADR](design/frame-release-range-adr.md) sections 2 and 3) binds
each admitted `bh` version to the measured digest the release workflow signed for it. It is a
**committed**, append-only table in the runtime database; a revocation is a `revoked` tombstone
row, never an edit. It is opt-in: nothing reads it until a frame has a release policy, and an HQ
without the table behaves exactly as before.

- **Provision** once, server-local: `bh hq release-catalog provision` (the administrative
  operator settings file; idempotent) runs `provision_release_catalog`, which creates the empty
  table and commits it (a clean working tree is required). Frames provisioned afterwards get
  `SELECT` on it from the provisioning plan; a frame provisioned earlier reads it through its database-wide
  `SELECT`, and `check_provisioning` reports a frame that can do neither. Create the writer with
  `catalog_account_statements` (TLS-required, host-pinned) and bind it as `hq.sql.release_catalog`
  in the operator settings file. It is a different credential from the authority writer and holds
  no operator key.
- **Verbs** (hidden while ranges are dormant); all but `provision` are bound by that credential:
  `bh hq release-catalog import <version>` fetches the wheel and its Sigstore bundle,
  verifies the bundle, recomputes the measured digest from the wheel and appends the row (the
  bundle comes from GitHub's attestation API keyed by the wheel's sha256, the wheel from PyPI;
  there is no release asset);
  `verify [<version>|--all]` re-checks stored bundles with no fetch; `revoke <version> --reason
  "..."` appends a tombstone. A PyPI yank never revokes. `--bundle`/`--wheel` import local files (air-gapped)
  and `--trusted-root` verifies offline against a pinned `trusted_root.json`.
- **Verification is an optional extra**: `uv tool install --force 'beadhive[release-verify]'` (sigstore,
  Apache-2.0). The Nix flake already includes it, and a release-pointer host adds it with
  `bh host runtime stage <version> --extra release-verify`; the other native routes need the legacy
  uv fallback.
  Core, frames and every other command import without it.
- **Identity policy**: issuer `https://token.actions.githubusercontent.com`; SAN
  `https://github.com/beadhive/beadhive/.github/workflows/release.yml@refs/tags/v<version>`; a
  `refs/tags/v*` ref only; the certificate's source digest equal to the predicate's `commit`;
  the repository name **and** numeric ID. The subject must be the wheel being imported and the
  predicate digest must equal the digest recomputed from it.
- **Rules**: one active digest per version (a second one is refused until the first is
  revoked); a revoked digest cannot be re-activated.
- **Restore floor**: a same-sequence commit whose only diff is rows **added** to
  `hq_release_catalog` (or the one-time creation of the empty table) is reviewed and advances
  every reader's floor. An edited or deleted row, or any other change in the same commit, refuses
  with the usual `amended authority` message. The check is row level (`DOLT_DIFF`); the summary
  alone cannot tell an append from an edit.
- **Auto-import**: `hq.release_catalog.auto_import` (default `false`) runs a host-daemon timer
  that imports each PyPI release newer than the newest catalogued one, with the same
  verification. It does nothing until the first entry was imported by hand.
- **Per-artifact rows** (bh-crgwa7, [Rust ADR A12 amendment](design/rust-front-end-python-payload-adr.md#a12--the-wheel-is-the-primary-binary-channel-uv-is-a-prerequisite-for-the-standalone-shim)):
  `import` also appends one row per file PyPI publishes for the version (the pure wheel, each
  platform wheel and the sdist), holding its `version`, `kind`, `target` and `sha256`. The
  sha256 comes from the build provenance the release run's `attest-artifacts` job signed. That
  provenance is verified with the identity policy above. Its source digest must equal the
  manifest's `commit`, its workflow run must be the run that signed the manifest (a rehearsal
  on the same tag does not count), and its statement must name the file at that sha256.
  - **Storage.** The rows are `hq_release_catalog` rows in the namespaces
    `beadhive-artifact-<kind>[-<target>]` (for example
    `beadhive-artifact-wheel-aarch64-apple-darwin`), not a new table. The restore floor of every
    0.44.x and 0.45.0 reader accepts them as catalog appends, and readers of the `beadhive`
    namespace never see them.
  - **Writes.** On the SQL route the manifest row and the artifact rows of a release are one
    commit. On the api route each row is one signed import through hq-service's existing
    catalog route, the pure wheel's artifact row last. Re-running `import` fills in rows an
    interrupted import did not write. With the opt-in, host-local
    `hq.release_catalog.backfill` (default off), the auto-import also re-imports catalogued,
    unrevoked versions from 0.44.0 on that lack them, at most `backfill_max_versions` (default 1)
    per tick. An artifact's provenance bundle above hq-service's 16 KiB limit is imported without
    it on the api route, with a warning in the result.
  - **GitHub rate limit.** The importer reads GitHub's attestation API unauthenticated (60
    requests an hour; about six per version, the pure wheel's listing read once for both
    predicates). A 403 or 429 is transient: the auto-import ends the tick and retries on the next
    one without using up an attempt.
  - **Skips and refusals.** A file whose target this `bh` does not know is skipped with a
    warning (`artifact_warnings` in the result). A release before 0.44.0 has no build
    provenance and imports its manifest row only; from 0.44.0 on, missing provenance refuses the
    import. A fully air-gapped import (both `--bundle` and `--wheel`) has no PyPI listing and
    imports the manifest row only.
  - **Reading.** `bh hq release-catalog artifacts [<version>]` lists the rows. `verify` and
    `revoke` still cover the manifest row only.

### Soak check: sender stall (Φ3, O4) {#sender-stall-soak}

The Φ3 soak (O4) must show that a session sender which stalls for longer than `session_ttl_s`
costs eligibility but not the hive. While the sender is stuck, `authenticated_fresh_heartbeat`
turns false as soon as the row is older than the TTL. The director fails the frame over only
after the stall also outlasts `failover_after`, by both server staleness and its own observed
window. A stall that ends before then leaves a fresh session and no placement change. Time
decides when to reassign a hive, never who may write: the hive's `bh_writer` decides that.

The check is
`test_sender_stall_longer_than_the_ttl_is_stale_but_fails_over_only_past_failover_after` in
`tests/test_sender_stall_protocol.py`: two stalls, one shorter and one longer than
`failover_after` (four TTLs). Since bh-utvyj it runs on the HQ storage port's in-memory fake,
whose injected clock is at once the sender's cadence, the store clock that stamps renewals and
measures ages, and the director's window, so it needs no server and no waiting. The SQL those
steps map onto (the one-`UPDATE` renewal and the eligibility statement) is proven on a real
server by `tests/test_hq_sql_session_int.py`. The gate runs it with a 2 s TTL. For the soak,
scale it to the production timer:

```sh
BH_M10_SESSION_TTL_S=60 uv run pytest -p no:cacheprovider -s \
  tests/test_sender_stall_protocol.py
```

Each run prints one `BH_M10` JSON line with the TTL, `failover_after` and the measured
`due_after_stall_s`. The soak passes when every run is green and the due time stays just
above `failover_after`. `BH_M10_SEEDS=0,1,…` widens the fixed-seed product schedule of the
M10 suite (`tests/test_fence_composed_int.py`) in the same way.
