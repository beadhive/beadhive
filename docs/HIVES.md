# Hives — onboarding & identity

A **hive** is a repo's beads database. This covers turning a repo into a hive and how `bh`
derives its identity (modules: `hive.py`, `identity.py`; prefix logic in `registry.py`).

## Identity from the path

`bh` derives a repo's `(group, org, repo)` from its location under the git-workspace root
(`$GIT_WORKSPACE`, default `~/workspace`): `<group>/<org>/.../<repo>`. The first segment is a
repo-group's **path** — not necessarily the provider TYPE (github/gitlab/gitea); a group's
`path` and `provider` can differ (see [INTEGRATIONS.md](INTEGRATIONS.md#git-workspace)). This
is the fast path used by `bh bd create` (the triplet) and `bh hive init` (registration).
Outside that layout, path-derived features degrade gracefully
(`identity.py:workspace_identity` returns `None`). The stored `managed_repos[].provider` field
name is unchanged for backward compatibility — it holds the group path.

## `bh hive init`

Run **from inside the target repo**:

```sh
bh hive init [--furnish] [--claude] [--plugin orca] [--kind K] [--prefix P] [--yes] [--dry-run]
```

Flow (`hive.py`):

1. Derive `group/org/repo` from the path (`group` = the repo-group path, not necessarily
   the provider type — see [INTEGRATIONS.md](INTEGRATIONS.md#git-workspace)).
2. **Classify** the repo (`registry.classify`) → its *kind*.
3. Resolve/derive the **prefix** (`registry.derive_prefix`), or use `--prefix`.
4. **Required-org check** — if the org's policy is `required`, the prefix must start with
   `<code>-`; otherwise it's blocked (a registration invariant, always enforced).
5. **Materialize beads** — when origin already carries `refs/dolt/data` (furnished or
   zero-footprint alike), a **replica bootstrap**: `bd bootstrap` with
   `BEADS_DOLT_SHARED_SERVER=1`, into a database named from the registered prefix (stamped
   into `.beads/metadata.json` first, never bd's generic default), with the shared server
   started only if nothing answers. On a busy executor whose other hives' bd servers hold
   bd's shared Dolt gate, bd's bounded exclusive wait is refused; for a database that does
   not exist yet the bootstrap then re-runs once through the running shared server without
   that gate — no bd server is ever stopped or restarted (bh-pjhwe). That retry also covers a
   furnished hive whose tracked `.beads/config.yaml` sets `dolt.shared-server: true`: bd reads
   that key through its config layer, where the `BD_DOLT_SHARED_SERVER` env binding outranks
   config files, so the retry sets it `false` for that one bd process (the tracked file is never
   edited) and drops any `BEADS_DOLT_DATA_DIR` that could aim the gate back at the shared dir
   (bh-jktzj). Otherwise
   zero-footprint (default) runs `bd init --setup-exclude --shared-server …` with bd's stray
   `.gitignore` block relocated into `.git/info/exclude`, and furnished runs `bd init
   --prefix <p> --shared-server --skip-agents --skip-hooks --init-if-missing
   --non-interactive`. A frame that is ineligible only because it lacks a registered hive's
   replica may still run `bh bd bootstrap` there to create it (not for an HQ-declared
   `dolt_remote`, where re-running onboard is the remedy). Every FRESH hive lands on bd's shared
   server — the fleet's target mode and the default for newly-onboarded hives, not per-hive
   opt-in (`docs/design/dolt-server-mode-adr.md`, `bh-areg.7`). Skipped entirely (idempotent
   no-op) when `.beads/` already exists — an EXISTING hive, embedded or otherwise, is never
   touched by re-running `hive init`/`hive onboard`; moving one is `bh hive migrate-storage`'s
   job, a deliberate operator action.
6. Register `{provider, org, repo, prefix, kind, upstream?, furnish}` in `config.yaml`.
7. Optionally install agent extras (`--claude`, `--agents`, `--skills` — each implies
   `--furnish`).
8. **Footprint** — settle the declared footprint (below). Zero-footprint: ensure `.beads/`
   stays stealth-excluded, commit nothing. Furnished: drop the stealth exclusion and commit
   the onboarding artifacts; a green furnished init/onboard ends with a **clean working
   tree** (and a clean `bh hive survey` row).

`--dry-run` prints the plan and changes nothing.

### Push-access probe: confirmed, denied, unknown

Onboarding probes whether you can push to the repo (GitHub `viewerPermission` via `gh`) and the
answer is **tri-state** (bh-9eua2):

| Answer | Meaning | Onboard |
| --- | --- | --- |
| confirmed | `ADMIN` / `WRITE` / `MAINTAIN` | unchanged: beads remote kept, bead database published |
| denied | a definite `READ` / `TRIAGE` / `NONE` | `sync.remote` unset, local store, registered **local-only** (below) |
| unknown | no definite answer | **refused** before anything mutates |

Unknown covers four causes, each named in the refusal with its remedy: `gh-missing` (gh not on
PATH: install gh and `gh auth login`), `probe-failed` (gh exited nonzero: `gh auth status` /
network), `unparseable` (bad JSON or an unrecognised permission) and `no-probe` (the provider has
no probe). Previously every one of these silently took the denied path yet still registered the
hive fleet-wide, so other frames then required a replica that was never published.

**Non-github providers now refuse.** They used to be treated as no-access and onboarded local;
they have no probe, so they are unknown and refuse unless opted in. The opt-in is the existing
`--skip-check push-access-confirmed`: it knowingly accepts the local path (beads remote left
unset, as for denied; bh-dhl6's rule that beads never point at a repo we cannot confirm we own
is unchanged). External hives (pull-only) are exempt, and an already-initialized store is not
re-probed.

### Local-only hives (bh-sj2bf)

A hive whose bead database was never published cannot be replicated: other frames cannot clone
it, and a second host that onboards it would mint a second, unrelated database under the same
prefix. Such a hive is registered **local-only** to the host that owns it, with
`managed_repos[].local_only: {owner_host, reason}` ([CONFIGURATION](CONFIGURATION.md#local-only)).
The design is [`docs/design/local-only-hives.md`](design/local-only-hives.md).

A first onboard (no registry entry yet) records the marker, owned by this host's `host_id`, when:

| Reason | When |
| --- | --- |
| `push-denied` | push access is **denied** and origin has no `refs/dolt/data` to bootstrap from |
| `opt-in` | `bh hive onboard --local-only` (beads remote unset and nothing published, even with confirmed push access), or an unknown probe accepted with `--skip-check push-access-confirmed` |
| `external` | `--kind external`: an external hive is never published |
| `migrated` | `bh hive repair --local-only --yes` on an existing unpublished registration |

`--local-only` applies to a first onboard only; it refuses on a hive already registered as
replicated. A re-registration (`--force`) carries an existing marker unchanged. The onboard
summary and its `warnings` name the registration; the `--json` result has no new property.

What the marker changes:

- **hives-ready.** Every other frame skips the hive instead of requiring a replica, and names it
  in the evidence: `measured check passed; skipped (local-only on another host): tl` (prefixes
  only, never host ids). The owner still requires it. A host with no readable `host_id` cannot
  prove it is not the owner, so it still requires it (fails closed). A non-owning frame
  therefore stays eligible for every other hive.
- **Leases and claims.** Only the owner may lease or claim the hive's beads. A bound frame
  fails the `local_only_owner` eligibility predicate (`frame <id> ineligible: local_only_owner`);
  a legacy host is refused with `hive tl is local-only on host <label> (<host_id>); only that
  host may lease or claim its beads`. A `--force` takeover is refused as well; there is no
  override.
- **Onboarding elsewhere.** On any other host, onboard refuses in its `resolve` step, before it
  clones or creates a database, with the non-overridable check `local-only-owner`.
- **Host retire.** `bh host retire` refuses while the host owns local-only hives (it would delete
  the only copy) and names the remedy: `bh hive replicate <prefix>`, or remove the hive first.
  There is no override.

**Rollout floor.** A frame running a release older than 0.39.0 cannot read `local_only` (every
config section forbids unknown keys), so writing it would fence that frame. Onboard (when it
would record the marker) and `repair --local-only` refuse while any frame attests an older
release; this has no override. Frames whose release is unknown are waived only with
`--allow-unknown-readers`. Legacy hosts that are not frames cannot be measured and remain the
operator's responsibility.

**Leaving local-only:** `bh hive replicate <hive>`, run on the owner once it has push access:

1. requires a **confirmed** push probe (denied or unknown refuses);
2. refuses when origin already carries `refs/dolt/data` (another database was published there),
   and refuses when origin cannot be probed (`git ls-remote` failure is never read as "empty");
3. restores the beads remote, then publishes through onboard's publish leg;
4. verifies that origin now carries `refs/dolt/data`;
5. only then deletes `local_only`.

Any failure leaves the hive local-only, and a failed publish or verify unsets the `sync.remote`
it restored (warning if that unset fails too). **Recovery:** when origin already carries this
hive's own `refs/dolt/data` (a publish that landed but whose marker clear did not),
`bh hive replicate <hive> --already-published` restores the beads remote and clears the marker
without publishing. `bh hive repair --local-only` likewise refuses an origin it cannot probe.
`replicate` refuses an external hive. It also publishes an
unpublished registration that has no marker.

**Existing unpublished registrations.** `bh doctor` reports "registered hive is unpublished and
not local-only" for an entry that is not `kind: hq`, has no `local_only`, `dolt_remote` or
`stores`, has a local store on this host, and whose origin definitively carries no
`refs/dolt/data`. On the host that holds the store:

| Push probe | Fix |
| --- | --- |
| confirmed | `bh hive replicate <prefix>` |
| denied, or external | `bh hive repair --hive <id> --local-only --yes` (reason `migrated`, or `external`) |
| unknown | fix `gh` or auth and re-run; never guess |

`repair --local-only` refuses when another host holds an unexpired lease for the prefix, when
the entry already names a different owner, when this host has no store for it, and when origin
already carries `refs/dolt/data`.

### Declared footprint: zero by default, furnished on opt-in

Onboarding makes in-repo changes **only when declared**. The default is **zero-footprint**:
`.beads/` lives locally behind `.git/info/exclude`, nothing is tracked, nothing is
committed — bead state rides `refs/dolt/data` on the remote, not the working tree.

**Furnishing** (`--furnish`, or implied by `--claude`/`--agents`/`--skills`) is a conscious,
**ownership-gated** opt-in that puts AGF furniture into the repo's history. It is refused
without confirmed push access, and **external hives (forks / distinct-upstream repos) may
never be furnished**. The declaration is recorded on the registry entry (`furnish:
none|full`) and is sticky across re-onboards; entries without the key infer `none` for
forks and `full` otherwise (the pre-furnish behavior — zero migration).

- **Tracked (furnished hives only):** `.beads/config.yaml`, `.beads/metadata.json`,
  `.beads/.gitignore`, `.claude/settings.json`, and the managed
  `CLAUDE.md` / `AGENTS.md` hints. bd's own `.beads/.gitignore` keeps the local-only pieces
  (Dolt db, locks, backups) out of the commit. In Dolt-backed hives, `.beads/*.jsonl` is a
  derived local export, never tracked; `refs/dolt/data` carries authoritative bead state.
  Re-running furnished onboarding stages removal of legacy tracked exports while keeping
  their on-disk copies, then commits that repair with the scaffolding. Existing linked
  branches can still show export changes until they are refreshed, but worktree status
  excludes those artifacts when checking for operator work. JSONL-only `no-db` stores are
  authoritative and must remain tracked.
- **Host-local only** (`.git/info/exclude`, never the tracked `.gitignore`): `.bh/`,
  `.claude/settings.local.json` (the machine-specific sandbox grant), and — on
  zero-footprint hives — all of `.beads/`.
- Harnesses that only read `AGENTS.md` and have no `bh`-driven furnishing (e.g. Codex — see
  [AGF.md — Per-harness support matrix](AGF.md#per-harness-support-matrix)) can't see a
  zero-footprint hive's AGF setup; declare `--agents`/`--furnish` for those repos. OpenCode also
  reads `AGENTS.md` natively, but as of `--opencode` furnishing it additionally gets its own
  furnished seat defs (translated `.opencode/agents/`, MCP wiring, permissions, skills) the same
  way Claude Code does — `--agents`/`--furnish` is a fallback for OpenCode, not its only path in.

Furnished commits never litter duplicate identically-titled commits: the footprint step
amends an **unpushed** scaffold commit in place, and a later repair pass commits as
`chore(agf): hive scaffolding repair` instead of reusing the original subject
(`chore(agf): hive scaffolding (beads + agent config)`). Re-running `bh hive
init`/`onboard` on an already-diverged furnished hive applies the same repair — hive-state
residue (`.beads/`, `.claude/`, `CLAUDE.md`, `AGENTS.md`) does not trip the `dirty-tree`
gate. Until upstream `bd init --no-commit` lands, a furnished `bd init` still makes its own
scaffolding commit; bh sweeps everything else into the scaffold commit.

## Kinds (classification)

| Kind | Detected when | Prefix | beads |
|---|---|---|---|
| **org-native** | path org has `policy: required` | `<code>-<repo>` (enforced) | on |
| **personal** | personal account, kept long-term | `<code>-<repo>` (suggested) | on |
| **prototype** | personal account, org undecided (default) | bare `<repo>` | on |
| **fork** | `gh repo view` reports `isFork` | upstream identity | **off unless `--yes`** |

`registry.classify` checks, in order: excluded (refuse) → required-org → fork (via `gh`) →
personal-or-prototype. Forks are skipped unless `--kind fork --yes`; when opted in, their
identity reflects the **upstream** so they don't pollute org/personal rollups.

## Prefix derivation

`registry.derive_prefix` (mirrors the original `prefix` policy):

- `org-native` / `personal` → `<code>-<repo>`
- `prototype` → bare `<repo>`
- `fork` → `fork-<repo>`
- no kind → bare `<repo>` if globally unique, else `<code>-<repo>`

`<code>` comes from the org's registry entry, falling back to `sanitize(org)[:2]`. Names are
sanitized to `^[a-z0-9-]+$`. A prefix over 8 chars or one already in use produces a warning
(override with `--prefix`). The registry enforces global uniqueness.

## beads.role (bh-f3blt)

bd routes on its own `beads.role` git config key (`maintainer` | `contributor`) and, left
unset, falls back to guessing from remote shape (fork pattern → contributor; SSH/credentialed
HTTPS origin → maintainer; plain HTTPS → contributor; no remote → maintainer) — bd's own
doctor already warns `beads.role not configured (GH#2950)` on every hive that has never set
it. bh knows the authoritative answer per hive already (the registry `kind` above), so it maps
it explicitly instead of leaving bd to infer it from a repo's remote shape:

| Kind | beads.role |
|---|---|
| **org-native**, **hq** | `maintainer` — we administer it |
| everything else (**fork**, **external**, **personal**, **prototype**) | `contributor` — we don't own it the same way |

`hive_repair.expected_role(kind)` is the ONE place this mapping lives — `bh hive
onboard`/`bh setup` (set-if-absent, at onboard time), `bh doctor`'s `beads.role` section, and
`bh hive repair --role` all call it rather than re-deriving it. An existing value that already
matches is left alone; a value that **disagrees** is only ever *reported* by onboard (never
silently overwritten — bd's routing decision is not bh's to override without an operator
saying so) — `bh doctor` names the exact `bh hive repair --hive <id> --role --yes` fix, which
*does* apply the mapped value once explicitly invoked with `--yes`.

### An existing store's prefix wins over a derived one

Derivation answers the question only when nobody already has. A repo that carries a bead store
— a clone that brought `refs/dolt/data` down with it — already declares its own `issue_prefix`,
and onboard **adopts it**, reporting the disagreement on stderr (bh-ezrq9). Precedence, highest
first:

1. `--prefix <p>` — the explicit override.
2. The **registered** prefix, for a hive already in `config.yaml`. Re-registering under a
   re-derived prefix would orphan every existing bead id; `_note_prefix_drift` warns instead.
3. The **store's** own `issue_prefix`, read from the clone on disk.
4. `registry.derive_prefix`, above.

Onboarding `github/briancripe/nvidia-hackathon` used to register prefix `nvidia-hackathon` over
a store holding ~40 beads all named `nvhack-*`: a hive whose own beads were unreachable under
its registered name, and a second machine that re-onboarded to a different answer than the
first. That last part is what makes it more than cosmetic — cloning on a new host is supposed
to be a *sync*, not a migration.

Why provider isn't in the prefix and why it's stable: see [DESIGN](DESIGN.md#prefixes).

## Agent extras (independent, opt-in — each implies `--furnish`)

Bundled in the package, merged non-destructively (existing hooks/denies preserved).
`.beads/PRIME.md` is **deprecated** (steering is bh-owned; `bd prime` is no longer hooked):

- **`--claude`** → installs `.claude/settings.json` (a `deny` rule for `bd remember`) and a
  `statusLine` block so the TUI shows the active seat and hive. In **plugin mode** (default,
  `claude.source: plugin`) it also runs
  `claude plugin marketplace add` + `claude plugin install agf` — seat agents and role skills
  arrive via the `agf` Claude Code plugin rather than being copied into the hive. In **copy
  mode** (`claude.source: copy`) it writes `.claude/agents/` and `skills/` directly, which is
  the legacy behaviour suitable for offline or airgapped environments.

Use either, both, or neither. Default `bh hive init` writes no agent files (it passes
`--skip-agents --skip-hooks` to beads) and no tracked files at all (zero-footprint).

### Plugin mode vs copy mode

| | Plugin mode (default) | Copy mode (`claude.source: copy`) |
|---|---|---|
| Agent defs | `agf:<seat>` plugin, user or project scope | `.claude/agents/<seat>.md` in the hive |
| Role skills | bundled inside the `agf` plugin | `skills/` directory in the hive |
| `bh hive ready` skills check | passes when `agf` plugin is installed | passes when `skills/` dir is present |
| Offline / airgapped | requires plugin install at onboard time | works offline after copy |
| Local override | `.claude/agents/<seat>.md` outranks the plugin | n/a |

Configure via `claude:` in `~/.beadhive/config.yaml` — see [CONFIGURATION.md](CONFIGURATION.md#claude-section).

## `bh hive context` (session hooks — steering with zero repo files)

`bh hive context` is a hidden, read-only verb for **session-start hooks**: inside a registered
hive it prints the AGF steering text (the hint-stanza body plus this hive's
prefix / kind / footprint from the registry); with `--hook-json` it wraps that in the Claude
Code SessionStart `hookSpecificOutput.additionalContext` envelope. Outside a hive — or in an
unregistered repo, or on **any** internal error — it prints nothing and exits 0, because a
hook consumer must never break a session start.

This is how **zero-footprint hives** get in-session AGF steering with no tracked files: a
user-level plugin hook (see the bh Claude plugin) calls `bh hive context --hook-json` and the
registry, not the repo, supplies the context. Furnished hives get the same payload; their
CLAUDE.md/AGENTS.md stanza remains the harness-agnostic fallback.

## `bh hive add` / `bh hive rm`

`bh hive add` registers a triplet in the registry **without a `cwd`** and without running
`bd init`. Use it when the repo is remote or uncloned and you only need the registry entry:

```sh
bh hive add github/acme/infra
bh hive add github/acme/infra --prefix ac-infra --kind org-native
bh hive add github/acme/fork  --kind fork --upstream acme-upstream/infra
```

`bh hive rm` unregisters a hive by id — **registry-only**; it does not touch `.beads`, labels,
or the repo on disk:

```sh
bh hive rm github/acme/infra   # or any hive-match form the registry resolves
```

`bh hive rm` is **FLEET-WIDE**: `managed_repos` is shared fleet truth
(`config_partition.py`), so this drops the hive from every host's registry, not just the one
`rm` ran on. A host that only wants to drop its own local clone while the hive stays
registered for the fleet wants [`bh hive reclaim`](#bh-hive-reclaim), not `rm`.

Both `add` and `rm` are the control-plane equivalents of `hive init`'s side-effect; use
`hive init` (or `hive onboard`) when you have a local checkout that also needs `bd init`.

## `bh hive onboard`

`bh hive onboard` is the **end-to-end** path: it resolves the target directory under
`$GIT_WORKSPACE`, clones if absent, runs the full `hive init` logic (including `bd init`),
and syncs the hub — all in one command:

```sh
# Local folder already cloned — inits in place, syncs hub:
bh hive onboard github/acme/infra

# Remote repo not yet cloned — clones first, then inits + syncs:
bh hive onboard github/acme/infra --clone-url https://github.com/acme/infra.git

# Furnish + install hive furniture in one shot (owner-only):
bh hive onboard github/acme/infra \
  --claude --skills --observaloop --agents
```

`--clone-url` is **guarded**: the clone only happens when the target directory is absent. An
already-local folder is onboarded in place. This prevents cloning over a live checkout.

Options mirror `bh hive init`: `--furnish` (declare tracked furniture), `--claude` (settings,
seat agent defs, and statusLine), `--skills` (role skills), `--observaloop` (observaloop profile),
`--agents` (AGENTS.md hint), `--plugin NAME` (enable a plugin integration for this hive,
repeatable — e.g. `--plugin orca` registers the clone with orca; see
[INTEGRATIONS](INTEGRATIONS.md#orca)), `--force` (re-register), `--kind`, `--prefix`,
`--yes` (required for forks). `--local-only` registers the hive local-only to this host and
`--allow-unknown-readers` waives the rollout floor for frames of unknown release; see
[Local-only hives](#local-only-hives-bh-sj2bf).

## `bh hive ls` / `bh hive ls --available`

`bh hive ls` lists **registered** hives from the registry. `--available` switches to a
**discovery** view — repos tracked by git-workspace (`workspace-lock.toml`) that are **not**
yet registered — the candidates for `bh hive add` or `bh hive onboard`:

```sh
bh hive ls              # registered hives
bh hive ls --available  # discoverable-but-unregistered (zero API calls)
```

The `--available` view is a pure diff: git-workspace's tracked repos minus `managed_repos`.
No live API calls are made; it reads only the lock file and the registry.

## `bh hive survey`

`bh hive survey` is a **read-only fleet table** — one row per on-disk repo (registered and
tracked) — for onboarding triage. Run it before committing to an onboarding batch to see
which repos are easy candidates and which need attention first.

```sh
bh hive survey                     # all on-disk repos
bh hive survey --available         # unregistered candidates only
bh hive survey --sort difficulty   # easiest first; also: disk | age
bh hive survey --json              # machine-readable JSON (one object per repo)
```

### Columns

| Column | Meaning |
|---|---|
| `REPO` | `<group>/<org>/<repo>` triplet (`group` = the repo-group path) |
| `REG` | `yes` if already registered, `no` if a candidate |
| `CLASS` | registry classification: `org-native`, `personal`, `prototype`, `fork`, `excluded` |
| `COMMITS` | total commit count reachable from HEAD |
| `LAST-COMMIT` | date of most-recent commit (YYYY-MM-DD) |
| `AHEAD/BEHIND` | `+A/-B` totals across all local branches vs their upstreams |
| `DIRTY` | count of local branches with uncommitted changes |
| `DISK` | total disk usage (working tree + `.git`) |
| `DIFFICULTY` | `EASY` / `MEDIUM` / `HARD` / `NOT-A-CANDIDATE` — see below |

### DIFFICULTY semantics

DIFFICULTY combines three signal groups: registry exclusion, maturity (commit count and
last-commit recency), and cleanliness (the repo's `Category` from `safety.scan()`).

| Signal | Direction |
|---|---|
| `registry.classify` returns `excluded` | `not-a-candidate` (immediate short-circuit) |
| Commits `≥ 50` (mature) | easy signal |
| Commits `< 5` (immature) | hard signal |
| Last commit `≤ 90` days ago (recently active) | easy signal |
| Last commit `≥ 365` days ago (stale/abandoned) | hard signal |
| Category `READY` | easy signal |
| Category `WIP_AND_AHEAD`, `WIP_DIRTY`, `NO_ORIGIN_DIRTY`, `NO_ORIGIN_EMPTY`, `NOT_A_REPO` | hard signal |

Verdict rules:

- **`EASY`** — no hard signals and two or more easy signals. Safe to onboard with minimal
  ceremony; `bh hive ready` should pass immediately after init.
- **`MEDIUM`** — no hard signals but fewer than two easy signals. Proceed, but review the
  repo's state before onboarding.
- **`HARD`** — one or more hard signals. Resolve the blocking condition first: push pending
  commits, clean the working tree, or accept that the repo needs attention before it can be
  onboarded.
- **`NOT-A-CANDIDATE`** — registry policy says `excluded`; `bh hive init` refuses this repo.

Typical triage flow: `bh hive survey --available --sort difficulty` → start with `EASY` rows
→ confirm each hive after init with `bh hive ready [-v]` → use `bh doctor` for the
fleet-level aggregate health view.

## `bh hive retire`

`bh hive retire` is the **guarded teardown** command — the symmetric counterpart to
`bh hive onboard`. Run `bh hive survey` first to identify the candidate, then dry-run before
committing.

```sh
bh hive retire <hive> [--dry-run] [--backup] [--confirm] [--purge] [--discard]
```

`bh hive retire` is **FLEET-WIDE**: `managed_repos` is shared fleet truth
(`config_partition.py`), so its unregister step drops the hive for every host, not just this
one — even though the clone/worktree teardown it performs only ever touches this host's own
disk. If you only want THIS host to stop keeping a local copy while the hive stays registered
for the fleet (other hosts still hold it, or should still be able to `bh hive onboard` it
later), use [`bh hive reclaim`](#bh-hive-reclaim) instead.

### Orchestration order

1. **Assess** — `assess_retire` does a read-only all-branch scan. Returns one of three
   verdicts:
   - `SAFE` — every branch pushed, tree clean, no stashes, origin present.
   - `NEEDS_BACKUP` — work exists that would be lost: unpushed commits, branches with no
     upstream tracking ref, no-origin repos with commits, dirty working tree, stash entries,
     or detached HEAD commits.
   - `BLOCKED` — structural problem (`NOT_A_REPO`, or repo empty with no commits and no
     origin); cannot assess retirement safety.

   The assessment starts no server: the remotes of a Beads store inside the clone are read
   from its files with the `dolt` command. A store whose remotes cannot be read is
   `NEEDS_BACKUP`.

   A Dolt server is **the clone's own** only if it runs inside the clone and every data and
   settings folder it uses (`--data-dir`, `--multi-db-dir`, `--doltcfg-dir`, `data_dir` and
   `cfg_dir` of its `--config` file, databases linked into its data folder) is inside the clone
   and outside the shared server's folder, links followed. The run stops such a server (SIGTERM)
   right before the clone is moved or deleted, names the nested clone or worktree when the store
   is one's, and refuses if it does not stop. A refused run stops nothing. A server that runs in
   the clone and serves data elsewhere is left running and does not refuse the run. Any other
   server that uses something inside the clone is never stopped and refuses the run. Where `bh`
   cannot tell (a folder or config file it may not read, an option it does not know, or no
   process list) it signals nothing and the run refuses unless `--confirm`. The config file is
   read as it is now, so the database files a server holds open are looked at too: one outside
   the clone means it is not the clone's own. A server that starts between the last look and
   the move, or while `--purge` deletes, is not seen. Nor is another user's server
   whose folder cannot be read, unless it names a path inside the clone, on its
   command line or in a config file `bh` can read. That covers one started inside the clone with
   no path argument (under `sudo`, say), one whose config file `bh` cannot read but which points
   into the clone, and one that reaches the clone only by a relative path or a link from
   outside; none of them is stopped or refuses the run. `bh hive archive prune` uses the same
   check, with the same limits.
2. **Backup or consent gate** — `SAFE` proceeds. `NEEDS_BACKUP` requires `--backup` or
   `--confirm`. `BLOCKED` requires `--confirm`. After `--backup`, retire RE-ASSESSES; if
   the repo is not provably `SAFE` afterward, it refuses again (add `--confirm` to accept
   any remainder).
3. **Worktree teardown** — a probe pass (dry-run internally) discovers all dirty worktrees
   before any clean one is removed. Dirty worktrees need `--backup` or `--confirm`. Failed
   teardowns (git errors on clean worktrees) also gate the clone move.
4. **Archive + unregister** — the clone moves to `archive.dir`
   (default `$GIT_WORKSPACE/.archived`). Unregister is performed last, only once the
   move succeeds. `--purge` hard-deletes the clone instead of archiving.

### Flag reference

| Flag | Effect |
|---|---|
| `--dry-run` | Print the full plan; mutate nothing (default-safe) |
| `--backup` | Durably push `wip/retire-<date>` branches / publish no-origin repos, then retire |
| `--confirm` | Proceed past the safety gate, explicitly accepting any remaining data loss |
| `--purge` | Hard-delete the clone instead of soft-archiving it (still gated) |
| `--discard` | Delete the files found nowhere else that the refusal listed; `--confirm` does not imply it |

### The guardrail contract

**A repo never loses data without the operator's consent.**

- `assess_retire` scans ALL local branches, not just HEAD: unpushed commits, no-upstream
  refs, no-origin repos, dirty working trees, stashes, and detached HEAD WIP.
- `NEEDS_BACKUP` refuses unconditionally unless `--backup` (work reaches a remote) or
  `--confirm` (explicit acceptance of loss).
- After `--backup`, the orchestrator independently RE-ASSESSES. Retiring proceeds only if
  the repo is now `SAFE`; otherwise it refuses again.
- Dirty worktrees are probed before any clean worktree is removed — the "assess fully, then
  act" contract means a mixed-state hive never ends up partially torn down.
- A worktree it would remove, or with `--purge` the clone, that holds ignored files found
  nowhere else refuses the whole run before the backup, unless `--discard` is given
  ([the check](WORKTREES.md#what-is-kept-and-what-is-deleted)).
- Failed worktree teardowns prevent clone deletion; a live worktree must not be orphaned by
  moving the clone it references.
- `--dry-run` previews everything and mutates nothing.
- A commit that only a tag, note or other local ref reaches counts as unpushed work. `--backup`
  does not push those refs, and a pushed tag alone is not enough: put each on a branch of the
  remote. Or give `--confirm` without `--backup`: the clone is archived with them, and they go
  only if it is deleted (`--purge`, or `archive prune --discard`). `--confirm` also waives the
  dirty-worktree and `BLOCKED` gates.
- Soft-archive is the default (reversible); `--purge` and `archive prune` are the only
  irreversible deletes and both require explicit commands. `archive prune` keeps what
  [holds work found nowhere else](#bh-hive-archive-prune).

### Plugin notify on retire (WARN-ONLY)

Enabled plugins are notified when a hive retires, but the notify is **WARN-ONLY**: for orca
specifically, `orca project setup-delete --setup <id>` does de-register a repo upstream, but
retire only prints that command (plus `orca project setups --json` for finding `<id>`) as a
reminder rather than running it — `bh` never mutates `orca-data.json` to fake a removal. Run the
de-registration command by hand if you no longer want it tracked. See
[INTEGRATIONS](INTEGRATIONS.md#orca).

## `bh hive reclaim`

`bh hive reclaim` is the **host-local** counterpart to `bh hive retire`: same assess →
(backup|consent) → worktree teardown → archive/purge order, reusing `safety.assess_retire`
unchanged (losing this host's own unpushed work is exactly as risky as it is for `retire`),
but it **never unregisters**. `managed_repos` — and every other host's clone of the hive — is
left completely untouched; only this host's own clone and managed worktrees go away.

```sh
bh hive reclaim <hive> [--dry-run] [--backup] [--confirm] [--purge] [--discard]
```

Use it when this host no longer wants to keep a local copy of a hive that should stay
registered for the fleet (other hosts still hold it, or an operator may `bh hive onboard` it
again on this host later without re-registering). Everything under
[Orchestration order](#orchestration-order), the [flag reference](#flag-reference), and the
[guardrail contract](#the-guardrail-contract) above applies identically — the only difference
from `bh hive retire` is that step 4 stops after archive/purge and never touches the registry.

## `bh hive archive`

`bh hive archive` inspects and reclaims the soft-archive graveyard that `bh hive retire`
populates.

### `bh hive archive ls`

```sh
bh hive archive ls [--json]
```

Lists every `<group>/<org>/<repo>` clone under `archive.dir`, sorted oldest-first, with
age in days (directory mtime) and disk size. Prints a total at the bottom. `--json` emits
one object per repo with typed `age_days` and `size_bytes` fields.

### `bh hive archive prune`

```sh
bh hive archive prune [--older-than N[d]] [--all-ages] [--dry-run] [--discard]
```

Docker-`system-prune`-style reclamation. Removes archived repos whose age exceeds the
threshold and reports bytes reclaimed.

Age only picks the candidates. An archive is often the last copy of its hive, so each one is
checked first and **kept** when deleting it would lose something:

- ignored files that exist nowhere else, edits hidden from `git status`, or submodule content
  (the [removal check](WORKTREES.md#what-is-kept-and-what-is-deleted) of `retire --purge`, with
  the same list of files `bh` writes itself);
- uncommitted changes, stashes, and commits that no remote-tracking ref reaches: on a branch,
  a tag, a note, another ref, or a detached `HEAD` of the clone or of a linked worktree. A
  branch without an upstream or a detached `HEAD` whose commits are all on a remote does not
  count. A tag counts only when it reaches such a commit;
- a staged version in a linked worktree outside the clone that is not on that worktree's disk;
- a Beads database inside the clone that the `dolt` command cannot show to be on a remote:
  uncommitted changes, branches, tags or stashes no remote-tracking ref has, or other files
  beside the databases. This is read from the files; no server is started. Tables Dolt ignores
  are never pushed and are not asked about;
- a deleted worktree's record that holds something;
- a Dolt server running on the archive, or not being able to tell. `bh` stops no server here:
  `--discard` deletes the archive all the same, names the pid and leaves the process running.

Two things do not keep an archive; the prune says them and goes on, with the same exit status:

- annotated tags on pushed commits cannot be compared with the remote offline, so their number
  is given and their messages go with the archive;
- `bh`'s own copies (`refs/bh/backup/`, `refs/bh/release-recovery*/`, the `.refine-` and
  `.premerge-` safety branches) are ignored, as all of `refs/bh/` is; one that holds the only
  copy of some commits, for example because its branch was deleted, is named.

A hive's own check settings, such as `precious_globs`, apply only while it is still
registered; after `retire` has unregistered it, the global and default lists do.

It is also kept when the check cannot finish: it fails, the folder is not a git clone, or it
takes longer than 120 seconds for that archive. A kept archive is named with its size and the
reasons (file names and sizes, never contents), the others are still pruned, and the command
exits 1. `--dry-run` runs the same check and exits the same way. Save what you need from the
kept clone (push it, or copy the files out) and run the prune again, or delete it with
`--discard`. `--discard` also deletes what could not be checked.

| Flag | Effect |
|---|---|
| `--older-than N[d]` | Remove repos archived more than N days ago (`30` or `30d`); default: `archive.window_days` config key (30) |
| `--all-ages` | Remove every archived repo regardless of age |
| `--dry-run` | Preview what would be removed and bytes reclaimed; mutate nothing |
| `--discard` | Delete kept archives too, naming what each one holds before it goes |

Path-escape guard: every candidate is resolved and confirmed to be strictly inside
`archive.dir` before any `shutil.rmtree` call — a misconfigured or symlinked `archive.dir`
cannot cause collateral damage outside the graveyard.

### Archive config keys

| Key | Default | Effect |
|---|---|---|
| `archive.dir` | `$GIT_WORKSPACE/.archived` | Root directory for soft-archived clones |
| `archive.window_days` | `30` | Default `--older-than` threshold for `archive prune` |

```sh
bh config set archive.dir /mnt/cold/bh-archive
bh config set archive.window_days 60
```

## Helpers

```sh
bh hive classify <group> <org> <repo>             # print the kind (group = repo-group path)
bh hive prefix   <group> <org> <repo> [kind]      # print the derived prefix
bh hive ready    [-v]                             # hive readiness check (read-only)
```

`bh hive ready`'s `bd schema version` row learns this host's bd version with a scratch `bd init`
that is isolated from the host's bd server env and config and bounded by a timeout; a failure
shows as `warn` with `probe failed: <reason>` and the other checks still run (see
[DIAGNOSTICS](DIAGNOSTICS.md#bd-schema-probe)).

Registration, the registry schema, and how hives are validated live in [LABELS](LABELS.md).
Spinning up isolated worktrees for a hive (per bead/branch/session) lives in
[WORKTREES](WORKTREES.md). The control-plane role that drives these verbs is documented in
[CONTROL-PLANE.md](CONTROL-PLANE.md).
