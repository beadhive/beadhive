# Worktrees

bh-managed git worktrees live in a **shadow tree outside `$GIT_WORKSPACE`**, mirroring the
triplet path:

```text
<root>/<provider>/<org>/<repo>/<leaf>/
```

`<root>` depends on `worktrees.ephemeral` (default **true**):

| `ephemeral` | root | grants | lifecycle |
|---|---|---|---|
| `true` (default) | `<os-temp>/bh-worktrees` (disk-backed temp only — see [RAM-backed roots](#ram-backed-roots-tmpfs--ramfs)); on macOS the disk root instead — see [below](#macos-tmpdir-is-purged-bh-uwlsw) | none needed **only while the effective root is under the OS temp dir**; otherwise `bh hive init --claude` / `--codex` grants apply | session-scoped, disposable |
| `false` | `worktrees.path` (default `~/.beadhive/worktrees`) | `bh hive init --claude` writes per-hive grants | persistent |

Default-ephemeral keeps adoption zero-config: agents create a worktree, use it, and dispose
of it. There's no resume of abandoned long-running tasks yet, so persistence is opt-in.
Although `worktrees.ephemeral` is fleet policy, it may be overridden to `false` in the host
layer when a particular machine must retain persistent worktrees. This escape hatch is one-way:
a host cannot override a fleet requirement for persistent worktrees with `true`.

```sh
bh config set worktrees.ephemeral false --scope host
```

`$BH_WORKTREES` (legacy alias `WS_WORKTREES`) overrides the root in either mode (advanced / testing).

## macOS: `$TMPDIR` is purged (bh-uwlsw)

> **Caveat: hosts that already have worktrees under `$TMPDIR`.** On macOS every NEW worktree
> is created outside `$TMPDIR`, but worktrees that already live in `<os-temp>/bh-worktrees` stay
> exposed to the purge until you drain them. bh keeps finding them (it never moves or deletes a
> worktree for you) and warns loudly in `bh doctor` and on every `claim`/`ensure` until the
> temp root holds none. Drain it by finishing each bead there or running
> `bh work abandon <id> --rm`; empty leftover org/host directories do not count as "in use".

macOS periodic cleanup (dirhelper) deletes files under `$TMPDIR` (`/var/folders/.../T`) that
have not been accessed for about three days. A long-lived epic worktree there once lost its
`.git` file and 138 tracked files, and `git worktree list` showed it `prunable`. So on macOS the
**ephemeral default root is not `<os-temp>/bh-worktrees`**: it is `worktrees.macos_root` when
set, else the disk root (`worktrees.path`, default `~/.beadhive/worktrees`). Setting
`worktrees.ephemeral` therefore cannot send a seat back under `$TMPDIR` (see bh-suick).

- `worktrees.macos_root` (host-owned, default empty) overrides the macOS default root.
- `worktrees.macos_use_temp: true` (host-owned) opts back into `<os-temp>/bh-worktrees`; then
  the temp root is the primary root and no migration warning is shown.
- `$BH_WORKTREES` and `worktrees.ephemeral: false` + `worktrees.path` behave as before.

**Sandbox grants follow the effective root, not `worktrees.ephemeral`.** Because the macOS
ephemeral default is the disk root (outside `$TMPDIR`), a sandboxed Claude/Codex seat cannot
write there without a grant. `bh hive init --claude` / `--codex` (and `--global`), `bh hive
ready`'s `codex sandbox` line and `bh doctor`'s stale-grant warning all key off whether the
resolved root is under the OS temp dir (`worktrees_root_needs_grant()`), so the macOS default
gets a grant installed and checked. The grant covers the primary root only: a legacy in-use
`$TMPDIR` root is under the OS temp dir, which the sandbox already makes writable, so it needs
no grant of its own.

A leftover directory that is not a registered worktree (a stray leaf under the legacy temp
root) also keeps the legacy-root warning on; remove it by hand to clear the warning.

**New vs existing resolution.** Creating a worktree always uses the primary root
(`worktrees_root()`: disk root on macOS). Locating an existing one searches the primary root
first, then the in-use legacy temp root (`worktrees_roots()`), so claim, resume, ensure, show,
abandon, merge, prune/reclaim, doctor, `bh worktree list`/`status`, epic container and seat
worktrees, and cwd-to-hive reverse mapping all still find a bead that lives under `$TMPDIR`.
The live-worktree cap counts both roots. `bh worktree status` flags rows outside the primary
root as legacy.

**Gutted-worktree repair.** When `bh work claim` / `resume` re-attaches a directory that has lost
its `.git` file, bh repairs it instead of failing, but only when it can prove that is safe:
the directory is still registered in the main clone (`worktrees/<name>/gitdir` names it), HEAD
is on the expected bead branch, no merge/rebase/cherry-pick is in progress, the index has no
staged changes, and no tracked file on disk differs from HEAD. Then it re-creates the `.git`
file, rebuilds the index if it is missing, and restores only the *missing* tracked files
(never overwriting an existing file; untracked files are left alone). Otherwise it refuses with
the reason and changes nothing.

Known limitations of repair:

- **Deletions are not detected.** Missing tracked files are restored, so a deliberate
  uncommitted `rm` of a tracked file made while the `.git` file is also gone cannot be told
  from a purge and is resurrected (an unstaged deletion next to a modified file is refused,
  because of the modified file).
- **Sparse-checkout and submodule worktrees are refused** (`core.sparseCheckout`, an
  `info/sparse-checkout` file or skip-worktree entries; `.gitmodules` or gitlink entries in
  HEAD). An index rebuilt from HEAD would drop skip-worktree bits and materialise files outside
  the cone. Repair these by hand.
- **Failure rolls back.** If restoring files fails after the `.git` file was written, repair
  removes the `.git` file (and any index it created) and refuses, leaving the directory as found.

## RAM-backed roots (tmpfs / ramfs)

On many Linux hosts the OS temp dir is a RAM-backed `tmpfs`. Worktrees carry a per-tree
`.venv` and build caches, so a worktree root there turns every checkout into unreclaimable
memory pressure (a fan-out of agents can livelock the host). `bh` therefore detects
tmpfs/ramfs (via `statfs(2)` `f_type`) and:

- **Default (no config):** if `<os-temp>/bh-worktrees` would be on tmpfs/ramfs (and holds no
  worktrees yet), the ephemeral root falls back to the disk-backed `worktrees.path` (default `~/.beadhive/worktrees`).
  A disk-backed temp dir (e.g. `TMPDIR=/var/tmp`) is still used as before.
- **Explicit RAM-backed root** (`$BH_WORKTREES` or `worktrees.path` pointing at tmpfs/ramfs):
  creating a **new** worktree or a `verify-*` clean-validation checkout is refused with an
  error naming the opt-in key. Both share the same root and the same rule.
- **Opt in** with `bh config set worktrees.allow_tmpfs true --scope host` (host-owned key) or
  `BH_WORKTREES_ALLOW_TMPFS=1`. With the opt-in set, the old `<os-temp>/bh-worktrees` default
  applies again.

**Migration.** Worktrees already living under a tmpfs temp root are never touched or deleted,
and re-attaching an existing directory is never refused. While `<os-temp>/bh-worktrees` still
holds worktrees, the root keeps resolving to it so in-flight beads stay reachable, but creating
a **new** worktree or `verify-*` checkout there is refused with the opt-in message. Either set
`worktrees.allow_tmpfs: true` to carry on there until those beads land, or finish/`abandon`
them and remove the leftover directory; the next worktree then lands on the disk root.

## Reclaiming finished worktrees and the live-count cap

Worktrees used to accumulate (158 once, many for merged beads or abandoned `verify-*` runs).
Three mechanisms keep the live count bounded; the branch is always the durable artifact:

- **After a merge.** `bh work merge` / `bh work finish` remove the merged bead's worktree
  (`worktrees.reclaim_on_merge`, default on; `--rm` forces it for one call). A tree with
  uncommitted or untracked changes is **never** removed — it is kept with a warning. The same
  goes for a tree [holding ignored files worth keeping](#what-is-kept-and-what-is-deleted) and
  for an epic's worktree after `finish` / `land`; its container branch is kept with it. The
  merge still lands and the bead still closes.
- **Abandoned `verify-*` checkouts.** A clean-validation checkout is removed when its run
  ends (including on an exception or interrupt); one left behind by a killed run is reaped by the
  next validation run, `bh worktree prune`, or a provision that hits the cap.
- **A cap.** `worktrees.max_live` (default 64, `0` = off; `BH_WORKTREES_MAX_LIVE`; host-owned)
  bounds the live worktrees under the root. Provisioning a new one at the cap first reclaims
  what `bh worktree prune` classifies SAFE (closed + merged + clean, plus orphaned `verify-*`
  dirs), then refuses with the count and the ways out if the host is still full. Re-attaching
  an existing directory and `verify-*` checkouts are never refused by the cap.

**Host degraded and HQ unreachable?** Use `bh worktree status --local-safe` then
`bh worktree prune --local-safe` (the existing `local-reclaim` alias remains supported) — see
[Partial degradation](#partial-degradation-bh-worktree-local-reclaim-first-line-procedure).

`bh doctor` prints the live count and size per filesystem against the cap
(`worktree_disk_usage.filesystems` in `--json`).

`bh doctor` also has a **RAM-backed storage** section (`ram_backed` in `--json`, bh-01asp). It
reports the filesystem type and current usage of the worktree root (which also holds `verify-*`
validation checkouts), `TMPDIR`, and bh's state dirs (home, cache, hub, HQ), and the host's swap
(`SwapTotal` in `/proc/meminfo`). Warnings: a tmpfs/ramfs worktree root that is not opted in
(`worktrees.allow_tmpfs`), any bh state dir on RAM, and a host with **no swap** holding more than
`worktrees.ram_warn_gib` (default 4) GiB in RAM-backed storage. `ram_warn_gib: 0` turns these
warnings off; they never fail the doctor run.

Each is an ordinary linked `git worktree` of the hive's main clone
(`$GIT_WORKSPACE/<provider>/<org>/<repo>`) — the git admin files stay under the main clone's
`.git/worktrees/`, so `git worktree list` from either side sees it. Keeping the *working
dir* outside the workspace means:

- no collision with git-workspace's repo roots (it never manages anything under the root),
- "ours vs hand-made" is a pure path-prefix test (`bh worktree list` filters on it),
- bulk cleanup is one subtree — `bh worktree prune`.

## Never copy a linked worktree as a scratch directory

> **Warning:** `cp -r` of a linked worktree is not an isolated copy. In a linked worktree,
> `.git` is a **file** containing a `gitdir: <path>` pointer. `cp -r` duplicates that pointer, so
> the apparent copy shares the real repository's refs and the linked worktree's index and `HEAD`;
> commits and resets in the copy can therefore affect the real branch and worktree state. `git clean`
> is different: it removes untracked files only from the copied working tree, not matching untracked
> files in the source worktree.

Recognize the condition before a destructive experiment:

```sh
test -f .git
```

Instead, create a real detached worktree or export a plain directory with no Git wiring:

```sh
# Option 1: an independent, detached Git worktree.
git worktree add --detach <scratch> HEAD

# Option 2: an exported directory with no Git metadata.
mkdir -p <scratch>
git archive HEAD | tar -x -C <scratch>
```

Override the root with `$WS_WORKTREES`, or (persistent mode) `worktrees.path` in `config.yaml`.

## Naming

Every managed branch is auto-prefixed **`wt/`** (applied centrally, never doubled), so each
mode only sets the suffix:

| Command | Branch | Leaf (dir) |
|---|---|---|
| `bh wt add -r R --bead ag-infra-7` | `wt/bead/ag-infra-7` (`worktrees.bead_branch`) | `ag-infra-7` |
| `bh wt add -r R --branch spike-xyz` | `wt/spike-xyz` (prefixed, not overridden) | `spike-xyz` |
| `bh wt add -r R` | `wt/session/<ts>-<rand>` (`worktrees.session_branch`) | `<ts>-<rand>` |

The leaf is the sanitized **last segment** of the branch (bead ids and session ids are
already unique, so the namespace prefix is dropped for a clean dir name).

The session fallback uses `ts` = UTC `YYYYMMDDTHHMMSSZ` (fixed-width, so a plain `ls` sorts
chronologically) plus a 4-hex-char random suffix for same-second collisions. `-r/--hive` is
optional — omitted, the hive is derived from the current directory.

## The worktree manager

Exactly **one** configured worktree manager executes worktree mechanics — `create` (a new branch
at the exact path bh computed), `attach` (an existing branch at the exact path), and `remove` (the
linked worktree only; the branch always survives). bh's own policy computes every branch name and
path; the manager never chooses either
([ADR](design/bh-mr9tk.2-worktree-manager-herdr-binding-adr.md)).

```yaml
worktrees:
  manager: native   # the default, and the only legal value
```

- **Explicit selection, no fallback.** `worktrees.manager` names the manager; there is no
  auto-detection and no plugin is ever consulted in registry order to create or remove a
  worktree. Any value other than `native` is refused: `bh config set` rejects it, every
  invocation logs a `config_literal_value_invalid` warning, and worktree create/attach/remove
  exit 1 with the reason instead of silently falling back to native git.
- **Attach never moves a branch tip.** Re-attaching an existing branch never merges, rebases, or
  fast-forwards it — even when its recorded base has since moved on. bh checks this itself rather
  than trusting a manager's `--base`-style flag: it reads the tip before and after the attach, warns
  when the base has diverged, and refuses if a manager ever moved the tip.
- **Observers stay separate.** Plugins still observe creation through `wt_creating` /
  `wt_created` (Repowise seeds its index this way); observers never own mechanics, and one failing
  observer never blocks a create. The old `wt_create` / `wt_remove` delegation hooks are retired —
  a plugin declaring either is refused — and Orca's delegation with them (see
  [INTEGRATIONS.md](INTEGRATIONS.md#orca-worktree-delegation-retired)).

The slots themselves (`worktree.manager`, `workspace.binding`) are declared on
`beadhive-plugins`; the spec/handle types and the native manager live in `beadhive-worktrees`.

## Presentation bindings (Herdr)

A presenter such as Herdr never creates or removes a worktree. It is a **workspace binding**:
zero or one per presenter, composed next to the one manager only when that manager does not
already bind the presenter itself (native binds nothing, so Herdr's binding is always composed;
a manager declaring `binds: ["herdr"]` would get no second binding). See the
[ADR](design/bh-mr9tk.2-worktree-manager-herdr-binding-adr.md) for the contract.

| Step | Herdr primitive | When |
|---|---|---|
| bind | `herdr worktree open --cwd <main> --path <exact> --label bh:<hive> --no-focus` | `bh plugin herdr launch` / `spawn`, after the native claim created or attached the worktree |
| release | `herdr workspace close <id>` | every Beadhive removal, **before** the native `git worktree remove` |

**The record.** Each bound worktree keeps its binding in its own Git per-worktree config
(`beadhive.bindingsession.herdr` = session, `beadhive.binding.herdr` = workspace id), so the
record follows the worktree and disappears with it. The session is written *before* the bind is
attempted: it is the durable "this worktree should be presented" intent. The workspace id is only
a cache — `herdr worktree list` re-derives it (`open_workspace_id`) — and it is re-verified
against Herdr before use, because Herdr reuses workspace ids after a close.

**Release order.** `bh worktree rm`, SAFE `prune`, and the merge/abandon/retire teardowns that
call them all remove through one lifecycle call that releases every recorded binding first and
only then runs the native remove, so a native remove without a prior release is not reachable
through Beadhive. The teardown saga order (stop agents → verify the final lease → close the
Space → classify → remove) and every classification outcome are unchanged: a binding never feeds
classification. Worktrees with no recorded binding never touch Herdr at all.

**Failure policy.** Herdr is presentation, never mechanics. Herdr unavailable at bind time leaves
the claim and worktree in place, keeps the intent recorded as a gap, and fails the launch at
`stage=workspace` with the repair route — nothing is rolled back. Herdr unavailable at teardown is
reported and the native remove still runs; the workspace Herdr keeps becomes an orphan labelled
`"bh:<hive> (deleted)"`.

**Status and repair.** `bh worktree status` verifies every recorded binding against Herdr and
reports gaps next to (never inside) the classification: human rows gain a
`binding-gap=herdr:<state>` tag and a summary line on stderr; each JSON row gains `bindings`
(`{"herdr": {"session", "reference", "live", "state", "detail"}}`) and `binding_gaps`
(`["herdr:<state>"]`).

| State | Meaning | Gap? |
|---|---|---|
| `bound` | Herdr binds the recorded workspace to exactly this checkout | No |
| `unbound` | present but unbound — the intent is recorded, no bind ever landed (crash between create and bind, or Herdr down at bind time) | Yes |
| `missing` | bound but missing — the recorded workspace is gone | Yes |
| `stale` | Herdr binds this checkout to a different workspace than recorded | Yes |
| `unrecorded` | Herdr binds it, but the id was never recorded | Yes |
| `unverified` | Herdr could not be reached; the state is unknown, not bound | — |

Every gap has one repair, the idempotent `herdr worktree open --path` re-bind (a repeat returns
the same workspace id). `bh plugin herdr launch` runs it automatically; the explicit operator
command is:

```text
bh worktree rebind [-r HIVE] [--bead ID | REF] [--session NAME] [--json]
```

Without a target it re-binds every worktree in scope that has a recorded binding (never one
nobody asked to present), then closes Beadhive-labelled orphaned `"(deleted)"` workspaces with
`herdr workspace close` — never a forced native remove of a worktree that is already gone. With a
target it binds that one worktree even without a record. It exits 1 if any step failed.

## Batch worktrees — `wt/batch/<group>` and `batch:<epic>` synthesis

A **batch** (or collapsed) run puts several beads in ONE shared worktree instead of one each.
Its branch is `wt/batch/<group>` (leaf: `<group>`) — the same `wt/` prefixing as every other
managed branch. Every member is claimed and merged as a unit through this one worktree
(`claim_group` / `merge_group` in `src/beadhive/work_group.py`), forked off the molecule base.
The batch completes **as a unit** — `submit --group` → `approve` → `merge --group` → `finish`,
not per-bead `submit`/`check`; see
[WORK.md — Completing a batch](WORK.md#completing-a-batch).

There are **two ways** a set of beads becomes a runnable batch, and they meet at the same
`wt/batch/<group>` path:

- **Planner-authored batch group.** The planner declares a shared `batch:<group>` label on
  each member up front (cohesion/size validated at plan time). `resolve_group` reads those
  existing labels and refuses a member with no `batch:` label or a mix of groups — the label
  is the precondition for the shared worktree. See
  [AGF.md — Batch groups](AGF.md#batch-groups-the-exception-to-one-bead-per-worktree) and
  [WORK.md — Batch groups](WORK.md#batch-groups--when-not-to-batch) for the guards and cost
  trade-off.
- **Ad-hoc `batch:<epic>` synthesis (collapsed claim).** A collapsed run over an epic the
  planner **never** batched has no `batch:` labels to satisfy `resolve_group`. Rather than
  weaken `resolve_group`'s refusal logic, `claim_collapsed` runs a **pre-step**
  (`synthesize_batch_labels`) that stamps a synthetic `batch:<epic>` label onto every ready
  child that carries no `batch:` label yet, so `resolve_group`'s existing precondition simply
  holds. It then delegates to the very same `claim_group` path the planner-batch flow uses.

The synthesis is **additive and idempotent**: a member already carrying a batch label
(planner-authored, or a prior collapse stamp) is left untouched and no other label is ever
removed, so re-running a collapse is safe. The result is one code path — the shared
`wt/batch/<group>` worktree — whether the `batch:` label was authored by the planner or
synthesized ad-hoc at collapsed-claim time. The dispatch config that triggers a collapsed
claim is documented in
[CONFIGURATION.md — work.dispatch](CONFIGURATION.md#workdispatch--collapsed-dispatch).

> **Constraint: `--collapse` requires fully un-batched epics.** A partially planner-batched epic
> (some children carry `batch:planner` labels, some do not) cannot be collapsed: `synthesize_batch_labels`
> refuses to stamp a mix of batch groups, and `resolve_group` rejects the mixed set with a loud error
> (`members span multiple batch groups`). This is safe — no data loss — but means collapsed dispatch
> targets only epics the planner never batched. If an epic has partial planner batching, fall back to
> per-group fanout or explicitly un-batch all children before collapse.

## Post-create init (declarative)

`worktrees.init` is a list of `{run, if_exists?, verify?}` rules. `if_exists` is a glob
evaluated in the new worktree; omit it to always run. Global rules run first, then the hive's
`worktree_init` extras. Each command is best-effort — a failure (or missing binary) warns and
the rest continue. Severity principle for the shipped defaults: optional provisioning
conveniences no-op (at most an info echo) when a repo hasn't configured them; the ⚠
warn-and-continue path is reserved for rules that actually ran and failed — which is why the
default justfile rule probes for a `setup` recipe before running it.

```yaml
worktrees:
  root: ~/.beadhive/worktrees
  bead_branch: "bead/{id}"
  session_branch: "wt/session-{ts}-{rand}"
  init:
    - {if_exists: "*mise.toml", run: "mise trust", verify: true}   # matches .mise.toml AND mise.toml
    - {if_exists: "pyproject.toml", run: "uv sync", verify: true}
    - {if_exists: "justfile", run: "sh -c 'if just --show setup >/dev/null 2>&1; then just setup; else echo \"just setup: not configured in this repo\"; fi'"}

managed_repos:
  - {provider: github, org: acme, repo: api, prefix: ac-api, kind: org-native,
     worktree_init: [{run: "just bootstrap"}]}
```

`mise trust` as a per-worktree rule is the fix for the mise trust-hash collision across
worktrees — each worktree is trusted explicitly on creation. A successful seat-init pass records
the ordered effective rule set in Git's worktree-local config. If `claim` re-attaches a checkout
after that rule set changes (or a legacy checkout has no stamp while rules are configured), it
warns without modifying the checkout and prints the remediation. Re-run and restamp the current
rules explicitly with `bh wt init <path>`.

### Declared toolchains (`toolchain:`) — knowledge-only

A repo can **declare** what it uses:

```yaml
worktrees:
  toolchain: just            # or a list: [uv, just]; per-hive: managed_repos[*].toolchain
```

The declaration is **knowledge-only metadata** — it never changes what runs. Init rules
come only from the explicit config above, and validation only from `work.validate_cmd`.
What it powers is discovery and suggestion: `bh toolchain list` (declared names + the
registry), `bh toolchain show <name>` (the entrypoints that toolchain reports in the
hive's main clone, plus the template's propose-only suggestions), and
`bh toolchain exec -- <argv...>` (invoke an entrypoint explicitly). Agents use those to
SUGGEST `worktrees.init` / `work.validate_cmd` values to the operator, who sets them
explicitly. `worktrees.toolchains: {name: template}` overrides the registry per name
(replace, not merge). Full design:
[design/toolchain-declaration.md](design/toolchain-declaration.md).

### The verify-environment contract (`verify: true`)

Package-manager init rules use the device-aware shared-cache resolver described in
[Framework cache locality](CACHE-LOCALITY.md). This applies equally to ordinary seat creation
and the ephemeral clean checkout below.

`bh work submit` / merge validate from a **throwaway clean checkout** (an ephemeral
`verify-*` worktree), so the result never depends on dirty local state. That checkout does
**not** get the full init pass — only rules flagged `verify: true` run there, after the
checkout and before `validate_cmd`. Observaloop provisioning and unflagged rules (seat
provisioning like `just setup`) never run per validation.

"Provisioned enough to validate" is the contract: after the verify-flagged rules, the bare
checkout must be able to run `validate_cmd`. Typically that means dependency sync (`uv sync`)
and trust stamps (`mise trust`). Flagged rules run on **every** validation (each gets its own
per-invocation verify dir), so keep them idempotent and cache-friendly — `uv sync` from a
warm cache is seconds. When validation fails in a verify checkout, the error output includes
a bare-checkout hint pointing here.

Upstream-native alternatives, if you'd rather not flag rules:

- **uv self-provisioning** — declare dev deps under `[dependency-groups]` and (optionally)
  `tool.uv.default-groups` in `pyproject.toml`; a bare `uv run` then syncs what it needs.
  Note extras (`[project.optional-dependencies]`) are **never** synced by default.
- **git post-checkout hook** — per githooks, `git worktree add` fires `post-checkout`, so a
  hook can provision every new checkout. bd's marker-managed shim at
  `.beads/hooks/post-checkout` preserves content outside its markers if your hive prefers
  hook-based provisioning. Caveats: it fires on every checkout, and a failing hook fails the
  checkout itself.

### Validation runs and verdict reuse

#### Host-wide admission and duplicate coalescing

Heavy validation is admitted through one uniform counting semaphore shared by every Beadhive
worktree and hive on the host. The default is deliberately conservative: **one heavyweight gate
at a time**. This is host policy, not a per-hive scheduling hint, so a hive-local
`managed_repos[*].work.validation_slots` value is ignored. Configure the host-owned value instead:

```yaml
work:
  validation_slots: 1
```

`BH_VALIDATION_SLOTS` has highest precedence, then host-level `work.validation_slots`, then the
default `1`. A non-negative integer is required; `0` disables admission and should be reserved
for a separately-contained CI host. The safe first tuning step on a host with measured memory and
I/O headroom is `BH_VALIDATION_SLOTS=2 bh work check <bead>` (or set the host config to `2`), then
observe peak memory, load and queue time before making that persistent. Slots are uniform in this
initial implementation: a gate consumes one slot regardless of its estimated CPU or memory cost.
Selective validation keys run beneath the enclosing check's permit, so they do not consume extra
slots. Parallel checks therefore need capacity for the checks themselves only; increasing
`BH_VALIDATION_SLOTS` to cover both checks and their nested keys is unnecessary.

The queue is visible (`queued for validation slot`, followed by `admitted ... executing`). Exact
concurrent `(hive, tree, command-hash)` requests serialize ahead of host admission, so followers
do not occupy a compute slot. They consume the leader's terminal green, red, or none result and
name its run ID and owner as a **coalesced** decision. A dead owner is marked `abandoned`; kernel
locks and the validation child are released, its verify checkout is reaped, and one follower may
become the replacement execution. Lock files are stable rendezvous points, not live-owner state.

**One lock order: identity before host slot.** No gate ever waits for an identity lock while it
holds a host slot, so two gates of one tree cannot deadlock however few slots the host has. The
reuse path (submit, merge, finish, land) and a remote placement's local fallback take the identity
first and the slot second. `bh work check` holds its slot across its whole lifecycle, so before it
dispatches any key it takes every identity it will run (keys and precheck) without waiting. If one
is busy, another gate is running that exact tree and command: the check gives its slot back, waits
for the identities, takes a slot again, and re-observes its keys, so it reuses the verdict the other
gate just wrote instead of running from its earlier snapshot (`waited for another gate's run of this
tree; re-observing before dispatch`). The port asserts the order: a thread holding a check's slot
that asks to wait for an identity, or for a second slot, fails with `LockOrderViolation` instead of
hanging (`tests/test_validation_lock_order.py`).

This repository also caps each `pytest -n auto` invocation at **sixteen xdist workers** via
`PYTEST_XDIST_AUTO_NUM_WORKERS=16` in the justfile. An operator may lower or raise that positive
integer explicitly; it controls fan-out *inside one admitted gate*, while `validation_slots`
controls how many gates can run. The test harness's `BH_DOLT_SLOTS` semaphore is narrower still:
it bounds real Dolt-server fixtures inside a pytest run and does not provide host-wide validation
admission.

The xdist comparison is a periodic, opt-in measurement:

```console
just benchmark-xdist workers="6,12,18,24" repetitions=3 output=/tmp/xdist-benchmark.json
```

That historical matrix can be replaced with a current-host matrix such as `8,16,24,32`; every
pytest launch still receives an explicit `-n` value, so the repository's sixteen-worker default
and its contract test stay unchanged. The command benchmarks both land partitions (`not
integration` and `integration`), prints a Markdown table, and writes detailed JSON with Git,
interpreter, pytest/xdist, CPU/memory, validation-slot, timing, result-count, slow-phase, and uv
cache-locality provenance. Validation slots include both the effective value and whether it came
from `BH_VALIDATION_SLOTS`, host config, or the default. Cache and interpreter-target filesystem
records include available bytes and inodes. Device equality reports hardlink capability and the
expected uv auto mode. A bounded preflight builds the local project wheel offline and asks uv to
materialize it into an isolated target below the external scratch root; the JSON and Markdown
summary record that probe target's device/capacity and uv's observed hardlink/copy fallback
outcome (or `unknown` with a diagnostic if the offline probe cannot run). Cache-source evidence
is matched against uv's resolved cache directory, including `UV_CACHE_DIR` overrides. Its scratch
root must be outside every Git checkout; the command refuses a root for which Git can discover a
containing repository before it starts pytest.

Real-Dolt fixture telemetry is also run-local: each marked test reports slot queue and hold
seconds separately in JSON, and the Markdown table shows their aggregate medians. Collection
interleaves ready non-Dolt work after each `BH_DOLT_SLOTS` sized Dolt wave so xdist can keep useful
workers moving while the filesystem locks remain the authoritative four-slot default bound.

Collection is also ordered longest-first (LPT) from the checked-in
`tests/harness/test_durations.json`, so the 300 s tests start first and short tests fill the
tail; tests absent from the file use the recorded median and follow the known-long ones. Refresh
the file from validation JUnit with `uv run python scripts/refresh_test_durations.py` (median per
test across `.bh/validation/runs/*/reports/*.xml`). The integration and stateful lanes use
`--dist worksteal`. Both are opt-out: `BH_TEST_DURATION_ORDER=0` disables the ordering,
`BH_TEST_DURATIONS_FILE=<path>` substitutes another file, and `BH_TEST_DIST=load` (or any xdist
mode) replaces `worksteal` in the justfile recipes. Dolt slot bounding stays the run-wide file
lock; `xdist_group` is deliberately not used.

To measure the effect, compare segment wall minus the ideal (sum of test seconds divided by
effective workers) over at least five runs each of a fence-touching and a typical selection, with
and without `BH_TEST_DURATION_ORDER=0 BH_TEST_DIST=load`.

Use `bh work check`, not raw `just check`, when the result should seed submission. A clean
`bh work check` writes the run and exact-tree verdict records, so the following `bh work submit`
can reuse them. `just check` launches the same project command outside the Beadhive lifecycle; it
cannot write a reusable verdict, participate in exact-key coalescing, or identify an owning
validation run.

Every validation execution has an authoritative manifest below
`<git-common-dir>/bh/validation/runs/<run-id>/manifest.json`; repeated gate decisions have
independent records below `validation/uses/`. A completed-green run produces a reconstructable
pointer keyed by **(tree hash, validate-cmd hash)** below
`validation/verdicts/<tree>/<command-hash>.json`. Each run records its host-slot index and queue
duration, and each use says whether it was coalesced with an in-flight leader. `bh work submit`
reuses a fresh **green**
verdict for the exact key and skips the redundant checkout (`✓ validation verdict reused …`),
so re-submitting unchanged content is a true no-op; `bh work review --run` reuses only with an
explicit `--no-fresh`. A red, none, stale, command-changed, or different-tree verdict always
revalidates. The landing boundaries
(merge, post-land, finish, batch land) consult it too, on **exact tree match only** — the ADR's
Decision 4, wired in bh-ku9n9.17. Because the key is `(tree, cmd_hash)`, a hit *is* that exact
match: a `--no-ff` land onto an unmoved base rides the tip's verdict, while a moved base, a
rebase of the same patch, a subtree, a changed command, an expired entry or a red one all miss
and run the gate for real.

**Recovery: a lost pointer heals from its manifest** (GitHub #89). The pointer is written after
the run's manifest completes, so a crash, OOM kill or `SIGKILL` between the two used to leave a
genuine green with no pointer, and the next boundary re-ran the whole gate. A verdict read now
repairs the pointer when the newest retained manifest for exactly that tree and command hash is
completed, qualifying-green and fresh, and hits — when the pointer is missing or still names the
previous green, the two shapes a crash leaves. A red, none, running, stale, contradictory or
different-identity manifest still misses and writes nothing, and a corrupt or disagreeing
pointer is still a miss (reindex rewrites it from the manifests). A green command inside a failed
overall invocation (a `finish` that then crashed) is still recorded as a green run; the
invocation itself still reports its failure. To rebuild pointers by hand, run
`bh work validation reindex [--rev REV | --tree TREE] [--dry-run] [--json]`: it rewrites a
pointer only from a completed, qualifying-green manifest, lists every other identity as
`refused` (or `revoked`, when it removes a pointer the manifests no longer support) with the
reason, and is idempotent (`unchanged` on a second pass). It never consults `work.ledger_ttl`;
freshness is still enforced on every read. Prefer it over `--override-validation`, which records
a bypass rather than the green that actually ran.

**The key is the tree, not the commit** (bh-ku9n9.3; `docs/design/attested-green-adr.md`). A
`--no-ff` merge onto an *unmoved* main produces a merge commit whose tree is byte-identical to
the branch tip's, so the run that validated the tip already exercised exactly the bytes the
merge produces — keyed on the commit sha it would be a new key, and a full re-run for nothing.
Two properties fall out with no hand-written invalidation rules: if main **moved**, the merge
tree differs from both parents and the lookup misses; and the scheme is **self-covering**,
because the justfile that defines the gate is itself a file in the tree, so editing the recipe
changes the tree hash and no verdict earned under the old one can be honored.

A verdict transfers on **exact tree match only** — never a same-patch-different-base rebase
(different content, never tested), never a subtree, never "close enough". The commit sha(s)
observed at a tree ride along as **metadata** (`sha`, `shas`), never as identity; nothing reads
them back. One thing a tree cannot cover: a test asserting on git **metadata** (`git describe`,
commit counts, tag-derived versions — this repo's exposure is commitizen via
`scripts/release-pin.sh`) is a function of history, not content, so those tests carry the
`always_run` pytest marker and are selectable as a set with `pytest -m always_run`. Point
**`work.always_run`** at that selection and a hit runs it before honoring the verdict — a hit is
"skip the expensive command", never "skip everything" — refusing the hit, and sealing the ledger
for the rest of the process, if it fails. Absent (the default) honors the hit whole. See
[WORK.md](WORK.md#the-always-run-set--workalways_run).

**Staleness is `work.ledger_ttl`** — an ISO-8601 duration (`PT30M` / `PT4H` / `P1D`), per-hive
over global, default `P1D`, which is exactly the 24h that shipped before it was configurable.
The realistic reuse window is minutes-to-hours: tune it **DOWN**, not up. A pass from this
morning is stronger evidence about an identical tree than one from last week, and a short TTL is
cheap insurance against environmental rot — a green recorded before a toolchain upgrade says
nothing about after it.

`bh work check` feeds the same run store (bh-i0p1.4): a green run against a **clean** worktree is
recorded exactly like a clean checkout's, keyed on that worktree's own HEAD — a dirty tree is
never recorded, since the uncommitted delta means HEAD no longer represents what actually ran.
This makes the ordinary `check` → `submit` sequence (unchanged sha in between, the `work` skill's
own step order) pay for validation exactly once: the `submit` that follows a green `check` hits
the reuse path immediately instead of re-running the full suite it just watched pass.

**Long verbs, invoked synchronously.** `check` / `submit` / `merge` all shell out to
`validate_cmd` — on a large suite this can run 5-15 minutes, long enough that a caller watching
for output rather than wall-clock can mistake a quiet stretch for a hang. `clean_checkout`
prints an inline heads-up right before it actually pays that cost (silent on the reuse fast
path, where there's nothing to wait on). The contract for an agent invoking any of these verbs:
call it **synchronously** and wait for that call's own return — a stalled call is a wasted
6-minute run at worst (`check` seeds the ledger even on a stall, per above), never a call that
silently does nothing. Don't background the call and poll for it; a watcher loop that outlives
the calling agent's own turn just strands the bead `in_progress` with nothing to show for it.
If a stall happens anyway, `bh work resume` reattaches and a retry at the same sha is cheap.
A submit's actual outcome is always readable from `bd` state (`bd state <id> review`, or the
`review:pending` label `bh work issue <id> --json` surfaces) — that, not an agent's own
end-of-turn report, is the authoritative "did it really submit" signal.

### The test-report drop zone (`BH_TEST_REPORT_DIR`)

Every validation subprocess — `bh work check` and every clean-checkout run — is handed
**`BH_TEST_REPORT_DIR`**, a fresh, empty, per-run directory. bh **never invokes a test runner**:
`validate_cmd` is a pipeline (`just check` is lint + lint-md + license-check + test), so bh runs
it verbatim, exports that one directory, and parses whatever JUnit XML the run leaves there.

**There is no bh config for this.** A hive opts in from its own already-maintained test config:

```toml
# pyproject.toml — pytest
[tool.pytest.ini_options]
addopts = "--junitxml=${BH_TEST_REPORT_DIR}/junit.xml"
```

`[profile.default.junit]` in `.config/nextest.toml` and a `reporters` entry in
`vitest.config.ts` are the equivalents. A hive that opts into nothing gets today's behaviour:
the variable is exported, nothing writes to it, and the ledger entry stays rc-only.

Three properties, binding:

1. **The exit code is the verdict.** An ingested report is *detail* recorded beside it — a
   report claiming everything passed against a non-zero exit code is surfaced as a discrepancy
   and the verdict stays red. A report can never upgrade a verdict.
2. **The directory is fresh per run**, so a report from a previous (or concurrent) run can never
   be read as this one's result. It is a drop zone, never a durable store.
3. **A missing or malformed report is not a failure** — it degrades to an rc-only verdict.

This repository's `scripts/pytest_with_report.py` opts every pytest recipe into the drop zone.
For a completed run, rank its slowest files and cases directly from the retained JUnit files:

```bash
uv run python scripts/report_timings.py <run-artifact-directory>/reports --limit 25
```

Set `BH_TEST_COVERAGE=1` on `bh work check` (or another Beadhive validation command) to add
pytest-cov XML beside that invocation's JUnit XML. Coverage is opt-in because collecting it under
xdist adds measurable cost; its files stay in the run artifact directory and never enter the
checkout. An unavailable report directory emits one warning, while pytest's exit code remains
authoritative.

Raw artifacts have no time-based expiry. They remain until an explicit CI upload handoff marks
them eligible for pruning. Even after that handoff, a running run, the run referenced by the
current exact-tree verdict, and the newest run for a tree with red or retry history are retained;
only superseded eligible directories are removed. The small control manifests remain as the
durable execution history after raw reports are pruned.

A fourth property belongs to the *ledger*, not the drop zone, and is the one an implementer is
most likely to get backwards: **an attestation only ever comes from a full, clean run.** A hive
that sets `work.validate_subset` gets a failure-scoped re-run loop in `bh work check`
([WORK.md](WORK.md#converging-on-failures--workvalidate_subset)) — a developer-loop convenience
that converges to a *candidate*. Converging is how a flaky suite gets laundered into green, so a
converged result is never recorded: the ledger is sealed for the rest of the process the moment a
subset command runs, and the gate (`submit` / `merge` / `finish`) never consults the key at all.
What a retry *does* earn is visibility — a test that failed and then passed at the identical tree
is named as **flaky** on the next green run.

See [`docs/design/attested-green-provider-adr.md`](design/attested-green-provider-adr.md).

## Cleanup

`rm` and `prune` remove now-empty triplet dirs (`<repo>`, then `<org>`, then `<provider>`)
up to — but never including — the shadow root. This only ever removes **empty** dirs:
another live worktree under the same hive stops the climb. Disable with
`worktrees.rmdir_empty: false` (omitting it is treated as `true`).

## Worktree status and safe prune

### `bh worktree status` — classification pre-flight

`bh worktree status` shows each managed worktree's determined status and whether it is
**SAFE** to remove:

```text
bh worktree status [-r HIVE] [--json]
```

Each worktree is classified into one of these states:

| Classification | Meaning | Safe? |
|---|---|---|
| `SAFE` | Bead is **closed**, or every exact batch-label member is closed; branch is merged into its parent; worktree is **clean** | Yes |
| `REVIEW` | Branch merged into parent, clean, but bead not yet closed (waiting on close) | No |
| `DIRTY` | Uncommitted changes in the working tree, excluding derived `.beads/*.jsonl` exports | No |
| `LANDED_REBASED` | Closed, clean branch whose **tip** is proven to have landed under different SHAs | Yes |
| `RETAINED` | Deliberately preserved branch with a queryable consumer and inline reason | No |
| `SUPERSEDED` | Explicit replacement relation, and patch-id or a merged pull request proves the tip landed | Yes |
| `STALE` | Closed terminal branch whose disposition is unknown, or whose tip is not proven to have landed; the reason is shown | No |
| `UNMERGED` | Legacy conservative vocabulary retained for machine compatibility | No |
| `ACTIVE` | Bead is open / in-progress | No |
| `UNKNOWN` | The bead could **not be resolved** — bh cannot say what this worktree holds | No |
| `DETACHED` | No branch checked out (detached HEAD) | No |
| `ABANDONED` | No bead id, including a batch worktree without complete all-closed + merged evidence | No |

**SAFE** is a conservative three-way conjunction: a worktree must satisfy *all* three
conditions — `closed AND merged AND clean` — before `prune` will touch it. For the
cleanliness check, Git's staged, unstaged, and untracked `.beads/*.jsonl` export
changes are excluded. Other `.beads/` changes still count as dirty, and so do untracked files and
submodule changes that `.gitmodules` or your git config hides from `git status`. This lets legacy
worktrees with only bead-store export churn expose their underlying state while furnished
onboarding removes tracked exports from new branch history. For `wt/batch/<group>`,
`closed` means a non-empty, exact `batch:<group>` member set in which every
member is closed and every member resolves to the same parent branch. Missing or contradictory
evidence leaves the worktree in place.

**Discovery failure.** If `git worktree list` fails for a hive, `status`/`prune` print a
`could not list git worktrees` warning on stderr and that hive contributes no rows: an empty list
plus that stderr warning means discovery failed, not that the hive has no worktrees. JSON stdout
carries no failure field (the hub inventory snapshot reports such a hive as `unavailable`).

#### `UNKNOWN` — a read failure is not a state

`UNKNOWN` exists because `ACTIVE` used to absorb it (bh-167s0). Measured on
`github/agentguides/runtime`: the hive's bead store returned zero issues, every lookup came
back empty, and `worktree status` reported **16 ACTIVE** worktrees to an operator asking
whether the clone could be archived — on a hive nobody had touched for six weeks. The two
answers a pre-flight must never conflate are exactly the two that were conflated:

- "this worktree holds open work" → do not remove
- "I could not read the bead" → *I cannot tell you*; do not decide on this

An `UNKNOWN` row is marked `?` in the tree, carries an `unknown_reason` naming **which** kind
of unresolvable it was (the store could not be read / the store answered with zero issues /
the store is fine and this one bead is missing, e.g. after a bead-prefix rename orphaned the
branch names), and taints its hive:

- `status` says plainly that the hive's classifications are **not a basis for a removal
  decision**;
- `prune` **withholds the whole hive** — including its `SAFE` rows, because whatever stopped
  one bead resolving stopped every other bead being *confirmed* — and exits non-zero;
- `rm` **refuses** the row unless `--force`.

A `DIRTY` row still preempts everything but `DETACHED`, but it now carries the classification
it is masking (`(under: …)` in the tree, `underlying` in `--json`), so a dirty-but-`SAFE`
worktree is distinguishable from a dirty-and-open one — and a dirty row cannot hide an
unresolvable bead from the warning above.

**Scoping rules:**

- `--hive <id>` — that hive only.
- No `--hive`, cwd is inside a hive root — that hive.
- No `--hive`, at the hub (not inside a hive) — all managed hives.

`--json` emits a JSON array of `WtStatus` records (`hive`, `leaf`, `branch`, `path`,
`bead_id`, `classification`, `merged`, `dirty`, `safe`, `underlying`, `unknown_reason`,
`disposition_reason`, `citing_bead`, `tip`, `unlanded_reason`) for downstream tooling. The
untrustworthy-hive warning is written to **stderr** in `--json` mode too: a consumer that only
counts `active` sees a plausible answer either way.

The command **always repopulates fresh metadata** before classifying — it never reads stale
cache data.

### What is kept and what is deleted

Removing a worktree deletes its ignored files. `status`, `prune`, the prune that the live cap
runs, `merge` and `finish` use one check for what must not go that way. A worktree that fails
it shows as `HELD`, and `merge` / `finish` keep it and name the files.

**Kept**, when git ignores it:

- A file whose name is in `work.precious_names` (env files, keys, certificates, credential and
  secret files, terraform state, SQLite and DuckDB databases with their `-wal` and `-journal`
  files), in any letter case, at the root or in any folder, `dist/`, `build/`, `target/`,
  `__pycache__/`, `.venv/` and `node_modules/` included.
- A nested repository (a `.git`, a bare repository, or a dolt `.dolt`) in any ignored folder.
- What `work.precious_globs` matches, and any other path of at least
  `work.precious_min_bytes` outside `work.junk_globs`. **Both see only the paths
  `git status --ignored` lists:** an untracked or ignored file, or a whole ignored folder as one
  entry. They do not look inside that folder, so `*.sql` keeps an ignored `backup.sql` at the
  root but not `other/backup.sql` in an ignored `other/` under the size threshold. To keep a
  file inside an ignored folder, add its name to `work.precious_names`.
- An ignored folder that cannot be read, a listed name that is not UTF-8, or a worktree with
  more ignored entries than one scan lists (500,000).

**Kept**, when only the worktree names it:

- A commit at a detached `HEAD` that no branch, tag, stash or remote reaches. The message gives
  the worktree, the newest such commit and the `git branch` command that saves them all.
- A commit an operation in progress notes, when nothing reaches it: where a rebase or bisect
  started, what a merge is merging, and the uncommitted work `--autostash` set aside, which
  `git status` does not show.
- A worktree whose `HEAD` cannot be read, or where git cannot answer.

**Kept**, when `git status` does not show it:

- An edit to a file marked assume-unchanged or skip-worktree. The message names the file. A marked
  file that is unedited, or absent (as in a sparse checkout), holds nothing. `status` and
  `prune --dry-run` do not look for these in the superproject; the removal does. In submodules,
  nested ones too, they count as files a submodule holds (below), so `status` shows them.
  `work refine` and a container or child refresh stop at such an edit in the superproject, also at a
  changed exec bit under `core.fileMode=false`, because git writes the file again. The message prints
  the `git update-index` commands, with names relative to the worktree root. One limit: git
  takes a `core.fsmonitor` at its word, so a monitor that answers wrongly hides an edit to an unmarked
  file from git itself, and from this check.

`merge`, `finish`, `rm`, `abandon --rm`, `retire` and `reclaim` ask about these; `status` shows
a detached worktree as `DETACHED`, which `prune` never removes. `--purge` does not ask them of
the main clone, whose refs go with it: the retire assessment covers that.

**A held worktree is not cleaned up by itself.** Run the `git branch` command from the message,
then `bh worktree rm <leaf> --hive <prefix>`. That needs no `--discard` when commits alone hold
the worktree; if files or something unreadable hold it too, it still refuses. `prune` never
removes a detached worktree, and saving its commits does not remove it.

A worktree on any branch, the bead's or another, or detached at a commit something reaches, is
not held by this: those commits stay. An unborn branch holds none. A commit made detached and
then left by switching away is only in the worktree's reflog, which is not read.

**Kept**, when only a submodule has it. Each worktree has its own store for every submodule, so
all of it goes with the worktree:

- A commit that no remote-tracking branch of the submodule reaches: at its `HEAD`, on a local
  branch or tag, in a stash entry, or noted by an operation in progress. A submodule's own
  branches do not count, unlike the superproject's. A commit that a ref in the main clone's store
  of the same submodule reaches is not lost and does not count. Two kinds of commit came from the
  remote and do not count either: where a shallow history ends, and what a tag reaches in a store
  with no sign of work. That is a store whose `HEAD` log starts at the clone, whose logs outside
  `logs/refs/remotes` record only `clone:`, `checkout:` and `branch: Created from`, and which has
  no stash and no other worktree. In any other store a commit that only a tag holds keeps the
  worktree, and the message names the tag. A `--single-branch` clone pinned to a tag's commit is
  kept until `git fetch --tags`.
- An uncommitted change, an edit hidden by assume-unchanged or skip-worktree, or a file the rules
  above keep, inside an initialized submodule.
- Any file in a submodule folder that is not empty and has no `.git`, as after
  `git submodule deinit -f`. Only an empty folder holds nothing.
- A submodule pointer that is not committed.
- Staged changes, or an operation in progress, in the store of a submodule that has no checkout,
  as after `git submodule deinit` or `git rm`. The message prints the command that writes the
  staged files into a folder beside the worktree.
- A submodule that cannot be read.

Nested submodules are covered, and so are embedded ones with their own `.git` folder and the
store of one that was removed from the index. A commit only in a submodule's reflog is not
read. `status` shows such files as `HELD`; the commits are asked about at removal.

`rm`, `abandon --rm`, `merge`, `finish`, `retire` and `reclaim` name every file before they offer
`--discard`. `prune` offers none and names 20; `status` prints all but edits hidden from git
status. Where files or something unreadable hold the worktree too, neither command below releases
it: `--discard` is still needed, and drops only what else is listed.

The message prints two commands, to be run by you; bh runs neither. The first keeps a copy on
this machine: in the main clone's store of the submodule, which releases the worktree, or in a
bare repository beside the worktree, after which `--discard` is still needed. The second pushes
to the submodule's remote as `saved/<commit>`, which releases the worktree and publishes the
commits to whoever can read that remote. git removes a worktree with submodules only with
`--force`, so the printed commands carry it, and `rm` then names every uncommitted change.
`retire` and `reclaim` cannot remove a worktree whose submodule git cannot read, even with
`--discard`: remove it with `bh worktree rm <leaf> --hive <prefix> --force --discard`, then run
them again.

Known limits: in a store with no sign of work, a commit is taken as the remote's when a tag
reaches it that was fetched from a local path or a bundle, or that `commit-tree` or `update-ref`
made without a log entry; so is one whose log entries were deleted, also with a removed worktree
of the submodule, or a stash that was tagged and then dropped. The message of a local annotated
tag on a commit the remote has goes with the store. Submodules that are partial clones or borrow
objects through alternates are untested.

**Deleted** with the worktree:

- Junk folders (`work.junk_globs`) apart from the names and repositories above. Their size
  does not count, and neither does the size of a folder holding a `CACHEDIR.TAG` (cargo's
  `target/`, tool caches) or of `.repowise/`.
- Files of installed packages, whatever their names: inside a package folder of a
  virtualenv's `site-packages`, or inside a `node_modules/<package>/` that has a
  `package.json`. **A file you put inside a package folder is deleted too.** A file directly
  in `.venv/`, `site-packages/` or `node_modules/` is kept.
- What tools generate: mypy's `.mypy_cache/<python>/cache*.db`, the seeded
  `.repowise` databases (both with their side files) and `.bh/otel.env`.
- Symbolic links. They are never followed, so what they point to is untouched.

The check reads names and file types only.

`prune` scans each worktree again right before removing it. `prune`, `merge` and `finish` ask
for commits and uncommitted changes after that scan, so work written while it ran is seen.

### A worktree whose folder is gone

Git keeps a record of each linked worktree in the main clone, in `.git/worktrees/<name>/`. When
the folder is deleted by hand, or purged from a temporary directory, the record is all that is
left, and it can be the only place that holds work. `bh` never runs `git worktree prune`. It
drops one record at a time, and only a **plainly empty** one: all of

- no submodule commit that its remote does not have, and no staged change or operation in
  progress in a submodule store;
- `HEAD` names a branch that exists, or a commit a branch, tag, stash or remote reaches;
- the index equals `HEAD`;
- no merge, rebase, cherry-pick, revert, sequencer, bisect or notes merge in progress;
- no refs of its own (`refs/worktree/`, `refs/bisect/`, `refs/rewritten/`), and no hand-made ref
  beside `HEAD` (such as `MY_HEAD`) naming a commit no branch, tag, stash or remote reaches;
- `config.worktree` has nothing beyond sparse checkout and what `bh` writes when it stamps a
  worktree (`user.*`, signing, `beadhive.*`).

Anything else, or a check that cannot run, keeps the record. So does a folder that is still
there without its `.git` file, and a locked record is left to git. A record without a readable
`HEAD` is held too. In a submodule store, a file only deleted from the index does not count:
git empties that index itself (`git switch --recurse-submodules`), and the file is in the commit.
`status` and `prune` show
such a worktree as `HELD`. `rm` (also with `--force`), `claim`, `assign`, `resume` of the same
bead or path, the cleanup after a `merge` or `finish`, and `retire --purge` keep it and say what
it holds. `retire` and `reclaim` without `--purge` leave it in the archived clone and name it.
`bh hive archive prune` removes archives by age alone, as for anything else in them, and names
each such record before it deletes the archive (`--dry-run` shows them without deleting). A refused
`claim` also prints the command that gives the record up (`bh worktree rm <id> --hive <prefix>
--discard`), and `abandon --rm` works on a worktree whose folder is gone.

A record is dropped by its own directory, never with `git worktree remove <path>`: that looks
the record up by path and deletes the folder too, which may be a new worktree by then. Just
before, `bh` checks again that the record is the one it judged, that its `.git` file is still
missing and that it is not locked. It then moves the record out of `worktrees/` (to
`.git/bh/dropping-*`), where `git worktree add` and `repair` cannot reach it, checks once more
and deletes it, or moves it back if the folder returned. Only a record judged plainly empty, or
one given up with `--discard`, is dropped at all. One that holds something and changes while it
is checked (its folder or a lock comes and goes) is still held; `claim` neither refuses for it nor
drops it, and git says why the attach fails. What remains is a `git` command that
read the record before the move and writes to it afterwards. `scripts/local-build.sh` clears
only the entry of its own build worktree.

To get the work back, recreate the folder and let git attach it again. `git worktree repair`
takes **no path** here: given the path of a folder that has no `.git` file, it fails.

```text
mkdir -p <path> && git -C <main clone> worktree repair
git -C <path> checkout-index -a     # the files, as last staged
```

If the record's index cannot be read, the message adds a command between the two that keeps a
copy of it beside the worktree and starts a new one with `git read-tree HEAD`; what was staged
is then only in that copy. Pasting the command again does nothing, and an earlier copy is never
overwritten.

Everything the record held is then in an ordinary worktree, and the checks and save commands
below apply to it. A folder that was **moved** needs only `git -C <main clone> worktree repair
<new path>`. Staged changes inside a submodule are not checked out again by `submodule update`;
the message prints the command that writes them into a folder beside the worktree.
`--discard`, in `rm`, `abandon --rm` and `retire --purge`, deletes the record with what it
holds, when the refusal or the run named it. A record no check named, because its folder was
there while it was judged, is judged again and kept if it holds anything.

Right before `--purge` deletes the clone, each worktree of the hive is looked at once more. One
that is there and not clean stops it unless `--confirm` is given or `--backup` left it that way;
one that is there, clean and holding something stops it unless `--discard` or `--confirm` is.

Not covered: a commit only a reflog names (as with any removal), edits that were never staged
(they went with the folder), and git's own `git worktree prune` and `git gc`, which drop these
records without asking `bh` (`gc.worktreePruneExpire` sets how old they must be).

### Removing on purpose: `--discard`

`bh work abandon <id> --rm`, `bh worktree rm`, `bh hive retire` and `bh hive reclaim` use the
same check and **refuse** when they would delete something it keeps. They refuse before changing
anything, name the files and their sizes, never their contents, or the newest unnamed commit,
and print the command to go on.
They never prompt, with or without a terminal. A scan that cannot finish refuses too.

`--discard` means: delete what the refusal listed, files and unnamed commits. No other flag
implies it. It deletes what is there **when it runs**, which can be more than the refusal listed
if files arrived since; `retire` and `reclaim` name what they deleted. With `--purge` it covers
files only: an edit or a commit made in the main clone after the assessment still refuses,
unless `--confirm` is given.

A locked worktree, a symbolic link in a worktree's place, or a folder that cannot be read or
changed is refused before anything is deleted, with or without `--discard`.

| Command | Refuses for | Notes |
|---|---|---|
| `bh work abandon <id> --rm` | the files and commits above, and uncommitted work | the bead and the worktree stay as they were |
| `bh worktree rm` | the files and commits above | with or without `--force`; without it git still refuses uncommitted work |
| `bh hive retire` / `reclaim` | the files and commits above, in every worktree it would remove | before the backup and before any removal |
| the same with `--purge` | also the files above in the main clone | an archived clone keeps its files, so is not refused |

`bh worktree rm --json` prints `removed: false` with `held` (path, bytes, note) and `reason` when
it refuses, and adds `discarded` when `--discard` deleted something. An entry for unnamed commits
also has `commit` (the newest one) and `count`; its `path` is not a file but `HEAD`, or the name
of the note in the worktree's git folder that records them, such as `rebase-merge/autostash`.

**What does not hold a `--purge`.** In the main clone, and only there, these exact paths are
left out because they are written again. Every other file holds, and the refusal names the
files and repositories to look at first, then `.beads/` and `.bh/` by file or subfolder.

| Path | Why |
|---|---|
| `.beads/.gitignore` | bd init writes it |
| `.beads/README.md` | bd init writes it |
| `.beads/.local_version` | bd records its own version on each run |
| `.beads/last-touched` | bd records the last bead written |
| `.beads/export-state.json` | bd's bookkeeping for its JSONL export |
| `.beads/dolt-server.port` | bd writes it when it starts a server |
| `.beads/dolt-server.pid` | bd writes it when it starts a server |
| `.beads/dolt-server.lock` | bd's lock file |
| `.beads/dolt.gate.lock` | bd's lock file |
| `.beads/embeddeddolt.gate.lock` | bd's lock file |
| `.beads/backup.lock` | bd's lock file |
| `.bh/otel.env` | bh writes it from the observability config (observaloop_env) |
| `.bh/observability/otel.env` | bh writes it from the observability config (observaloop_env) |
| `.bh/generated/module-inventory-v1.json` | bh's cache of the tree (open_overlap) |
| `.bh/generated/module-inventory-v1.key.json` | bh's cache of the tree (open_overlap) |
| `.beads/issues.jsonl` | an export, only when `metadata.json` says the store is on a server, the clone has no `dolt*` store folder and `no-db` is not set |

Expect a clone that has run validation to hold all the same: `.bh/validation/`,
`.bh/testreport/` and `.bh/release/` are records of past runs, under names that no list can
give. So do `.beads/config.yaml` and `.beads/metadata.json` where git does not track them, a
beads database in the clone, and build caches.

**A `.env` that a setup rule copies in** is a real file, so it keeps every such worktree. Have
the rule make a symbolic link to the one in the main clone instead: removing a link loses
nothing.

**Upgrade every host before setting `work.precious_names`:** an older `bh` rejects a config
that carries the key.

**To override:** `bh worktree rm <leaf> --hive <prefix> --force --discard` removes the
worktree with what it holds (`--force` alone does not). To stop holding a kind of file, set
`work.precious_names` (per hive or global; the list replaces the default, and `[]` leaves only
nested repositories, `precious_globs` and the size threshold). A `junk_globs` entry that names a
file (`scratch.db`) releases it; an entry for a whole folder (`dist/**`) does not release the
names inside it.

### `bh worktree prune` — SAFE-set removal

```text
bh worktree prune [-r HIVE]
```

`prune` removes only worktrees whose classifier sets `safe=true`: `SAFE`, `LANDED_REBASED`, and
`SUPERSEDED`. It never touches `RETAINED`, `STALE`, `DIRTY`, `UNMERGED`, `ACTIVE`, `UNKNOWN`,
`DETACHED`, or `ABANDONED` worktrees — and it withholds an entire hive that contains any `UNKNOWN`
row, exiting non-zero so an unattended caller cannot read a partial run as a complete one.

- **No confirmation prompt** and **no `--force` flag** — `bh worktree status` is the
  operator's pre-flight view.  Inspect the status output to understand what will and will
  not be removed before running prune.
- For each SAFE worktree removed, prune reports the path and branch.
- After removal, prune reports the count of SAFE worktrees pruned and lists any skipped
  non-SAFE worktrees with their classification, and why for a closed branch whose commits are
  not proven to have landed.
- A worktree or branch that changed after it was classified is kept and reported.
- `--hive <id>` limits scope to one hive (same scoping as `status`).

**The SAFE invariant**: `prune` removes a branch only when its present tip is a git ancestor of its
parent (`mol/<epic>` or the integration branch), or passes one of the checks below. The checks are
about the bead's own land: a child that was merged into its epic's container passes them even if
that container was later deleted without landing. A commit made after the land passes none of them.

**Squash-merged / PR-landed branches** (bh-v0wu): a branch landed by a GitHub **squash-merge**
is never a git ancestor of its parent. The landed detection for closed non-ancestor branches
therefore looks for proof about the branch's **tip**, in this order:

1. The merge itself: a commit in the bead's [`git.commits`](design/bead-commit-linkage-contract.md)
   is a merge commit whose second parent is the tip. A tip that is only recorded there was
   submitted, which proves nothing. Neither does a merge commit that git no longer has.
2. `bh worktree mark-landed` recorded exactly this tip (`git.landed_tip`).

   These two count only while the bead is closed as `merged` or `molecule landed`: a merge can be
   reset away, and a mark can be a mistake.
3. Patch-id equivalence of every commit (`git cherry`: rebase and cherry-pick lands), when none of
   them is a merge commit, which `git cherry` skips. It compares the diffs only: commits that
   differ just in whitespace or in their message count as equal.
4. A **merged GitHub PR from the branch that contains the tip** (`gh pr list --state merged
   --head …`, one call; GitHub-backed hives with `gh` on PATH).

Without proof the worktree is kept as `STALE`, and `status` and `prune` say why; when GitHub could
not be asked, they say that instead. A close_reason alone is not proof: it says that the branch
landed once, not that a later commit did.

`bh worktree mark-landed <bead-or-branch>` releases such a worktree. It asserts that the branch's
present tip landed: it records that commit in `git.landed_tip`, prints it, and closes the bead as
`merged` unless it is already closed as landed. It can be repeated, and a commit made afterwards
is kept again. Without a branch in this clone it records no commit and says so. This is an
operator assertion; prefer `bh work land` when a PR exists to check. To discard the worktree
instead, use `bh worktree rm <leaf> --force`.

For a deliberate non-landing, use `bh worktree mark-abandoned <bead-or-branch> --reason
pivot|superseded|obsolete`. Add `--retained-for <consumer-bead>` to preserve the branch as
`RETAINED`, or `--superseded-by <replacement-bead>` to make it `SUPERSEDED` only when patch-id or a
merged pull request (3 and 4 above) also proves that its commits landed. The command writes both an
authoritative close reason and a queryable Beads relation; `status` prints the reason and citing
bead inline. Without either relation option the explicit disposition is conservative `STALE`.

**Observaloop note**: `prune` never tears down a hive's observaloop profile.  The profile is
shared across all of a hive's worktrees; use `bh plugin observaloop down` to take it down separately.

### Scheduled fleet cleanup

`bh worktree prune` with no `--hive` is fleet-wide: it inspects every managed hive and still
removes only rows whose classifier sets `safe=true`. Use the supplied user-level systemd timer
when a host has systemd:

```sh
# Install the default six-hour cadence (choose any systemd duration).
scripts/install-worktree-prune-timer.sh --interval 6h

# Verify the timer is installed and see its next activation.
scripts/install-worktree-prune-timer.sh --verify

# Exercise the exact scheduled action once, without waiting.
scripts/bh-worktree-prune

# Stop and remove the timer, its service, and its interval override.
scripts/install-worktree-prune-timer.sh --uninstall
```

The installer copies its wrapper into `~/.local/share/beadhive/scripts/` and writes only
user-level units under `${XDG_CONFIG_HOME:-~/.config}/systemd/user/`; it needs no root access.
The timer starts five minutes after boot, then uses the configured interval. `Persistent=true`
makes systemd run a missed interval after the user manager returns.
For an unattended host, enable the user manager after logout once with
`loginctl enable-linger "$USER"`.

On a host without systemd, schedule the same wrapper with cron (example: every six hours):

```cron
17 */6 * * * /absolute/path/to/beadhive/scripts/bh-worktree-prune >>$HOME/.local/state/beadhive/worktree-prune.log 2>&1
```

Create the log directory first, then verify the job by running that absolute wrapper path once.
Cron does not inherit an interactive shell's `PATH`; set `BH_BIN=/absolute/path/to/bh` in the
crontab when `bh` is not in cron's path. Neither scheduler adds a confirmation prompt: the
existing classifier remains the sole removal guard.

### Partial degradation: `bh worktree local-reclaim` (first-line procedure)

**When the host is degraded and HQ is unreachable, run this first.** Memory or tmpfs pressure
can take HQ SQL (and the verified runtime config behind it) down; `bh worktree rm` and
`bh worktree prune` both need that config, so they fail with
`SqlConfigUnavailable: verified HQ config connection unavailable` exactly when the space
they would free is what HQ needs to come back (bh-o01m6). `local-reclaim` breaks that cycle:

```sh
# 1. Preview — classify and measure only (same checks, nothing removed).
bh worktree status --local-safe --json
bh worktree prune --local-safe --dry-run --json
# 2. Reclaim. JSON gives per-target results, reclaimed bytes and tmpfs before/after.
bh worktree prune --local-safe --json
# Narrow it: a root, a repo, explicit paths, or a precomputed list ('-' = stdin).
bh worktree local-reclaim --root /tmp/bh-worktrees
bh worktree local-reclaim --repo ~/workspace/github/org/repo
bh worktree local-reclaim /tmp/bh-worktrees/github/org/repo/bh-abc12
bh worktree local-reclaim --targets-from safe-leaves.txt
```

It never reads HQ, fleet/runtime config, the registry, or the daemon: the installed `bh` routes
`worktree status --local-safe`, `worktree prune --local-safe`, and
`worktree local-reclaim` (including recovery `--help`) to a stdlib-only module
before the rest of the CLI
is even imported. With no `PATH`/`--root`/`--repo`/`--targets-from` it scans `$BH_WORKTREES`,
else `<os-temp>/bh-worktrees` and `~/.beadhive/worktrees`.

It is **fail closed**. A candidate is removed only when every fact below is proven from local
Git and process state; otherwise it is kept and reported with a reason code:

| Check | Kept as |
|---|---|
| registered linked worktree of its repo (never the main worktree) | `not_registered`, `main_worktree`, `missing` |
| target and parent paths contain no symlinks; cache root and traversed parent paths contain no unsafe links | `unsafe_link` |
| no special filesystem nodes, nested mounts, or nested Git ownership | `ignored_precious`, `unsafe_link`, `ownership_unknown` |
| `git worktree lock` absent | `locked` |
| no tracked changes (including edits to files marked assume-unchanged or skip-worktree), non-ignored untracked files, or ignored precious files (only ignored `.venv` cache files and leaf links are disposable) | `dirty` |
| no merge/rebase/cherry-pick/revert/bisect in progress, no `index.lock` | `in_progress` |
| no local presenter binding or claim/incarnation record (inactive ownership cannot be proven locally) | `ownership_unknown` |
| no live bh validation marker (legacy leaf/checkout marker or current run-id pointer with authoritative running manifest) | `validation_active` |
| no readable local process has its cwd, root or an open file inside it | `in_use` |
| HEAD reachable from a base ref (`main`, `master`, `origin/main`, `origin/master`, or `--base`) and **not** on that base's first-parent line — i.e. it carries merged work | `not_landed`, `no_landed_work` |
| HEAD also reachable from persisted `origin/<base>` history; an unpushed local merge is insufficient | `publication_unknown` |
| any probe failed, timed out, or this user's process scan was incomplete or opaque | `ambiguous` |

The process check reads `/proc/<pid>/{cwd,root,fd}`. Processes of other users are not readable
and are counted, not matched. Your own kernel-hidden processes keep every candidate:
a process name cannot prove inactive ownership. `--strict-process-scan` remains accepted
for compatibility and the safety rule always applies.
A sandboxed process sees paths through its own mount namespace, so bh
validation runs are additionally protected by their `validation_active` marker.

A fresh seat whose HEAD still sits on `main` is `no_landed_work`: it may be about to be used,
so it stays. Squash- or rebase-landed branches are not provable locally and stay too; reclaim
them with `bh worktree prune` once HQ is back.
Removal refreshes registration, locks, HEAD, merge/publication ancestry, Git operation
markers, validation markers, presenter bindings, claim records, precious files and the
process table before `git worktree remove` (never `--force`), and branches are never
deleted. `--repo` also lists a repository that has records of missing worktrees, under
`stale_admin`, and leaves them: [such a record may hold work](#a-worktree-whose-folder-is-gone),
which `bh worktree prune` judges.

Exit status: `0` the run completed (kept targets are expected), `1` a removal failed or a path
named on the command line was kept, `2` usage. When `bh worktree rm`/`prune` hit
`SqlConfigError`, their error output points here.

## Commands

```text
bh worktree add    [-r HIVE] [--bead ID | --branch NAME] [--dry-run|--preview] [--json]  # short: bh wt add
bh worktree list [--json [--hive HIVE] [--state STATE] [--limit N] [--cursor TOKEN]]
                                                                      # managed only
bh worktree path   [-r HIVE] [--bead ID | REF]                        # abs path (for scripts)
bh worktree init   PATH                                               # re-run init ops
bh worktree rm     [-r HIVE] [--bead ID | REF] [--force] [--json]      # releases bindings first
bh worktree rebind [-r HIVE] [--bead ID | REF] [--session NAME] [--json]  # repair binding gaps
bh worktree status [-r HIVE] [--json]                                  # classification pre-flight
bh worktree prune  [-r HIVE]                                           # SAFE-set only (no confirm)
bh worktree local-reclaim [PATH…] [--root DIR] [--repo DIR] [--targets-from FILE] [--base REF]
                  [--strict-process-scan]
                  [--dry-run] [--json]                                # HQ-independent, fail closed
bh worktree mark-landed [-r HIVE] (BEAD | BRANCH)                      # assert out-of-band landing
bh worktree mark-abandoned [-r HIVE] (BEAD | BRANCH) --reason REASON  # record non-landing
```

## Driving bh worktrees from an orchestrator

The commands above are also a **stable porcelain** for an external orchestrator (an agent
harness like Orca, or any script) that wants to drive bh worktrees from *outside* a `bh`
process. (The inverse — a plugin taking *over* bh's own worktree creation through
`wt_create`/`wt_remove` — is retired; see [The worktree manager](#the-worktree-manager).)
`add`, `path`, `rm`, and `status` each speak `--json` (or, for
`path`, a script-stable plain-text form), so a driver never has to scrape human-formatted
output.

### The flow: preview → create → run → submit → prune

```sh
# 1. preview — read-only, zero side effects. What WOULD `add` do?
bh worktree add --bead bh-73rz.4 --preview --json

# 2. create — the same call without --preview/--dry-run. Idempotent: re-running it after
#    the worktree already exists just re-attaches (`would: reuse`/`attach` from step 1).
bh worktree add --bead bh-73rz.4 --json

# 3. run — hand the bead to a coding agent IN that worktree. `bh worktree path` (or
#    `bh work` verbs, which accept --bead the same way) resolves the directory.
opencode run "implement bh-73rz.4" --dir "$(bh worktree path --bead bh-73rz.4)"

# 4. submit — inside the worktree (or scripted with `bh work submit <id>` from anywhere,
#    since `work` verbs resolve the worktree themselves) once the change validates.
bh work submit bh-73rz.4

# 5. prune — reclaim SAFE (closed + merged + clean) worktrees once review/merge lands.
bh worktree prune
```

`bh work claim <id> --preview --json` / `bh work assign <id> --to <name> --preview --json`
give the same read-only preview **plus** the identity (author/email/signing) that verb
would stamp — useful when the orchestrator, not `bh`, is the one launching the coding agent
process and needs to pre-flight what identity that agent will commit as. They are read-only:
no `bd` write, no git write, nothing provisioned.

### The JSON schema

`add --dry-run`/`--preview` and non-preview `add --json` (once it has actually created or
attached the worktree) emit the **same shape**, so an orchestrator parses both phases with
one parser. Preview additionally computes `would`/`start_point`; the real, post-create call
replaces `would` with `created: true`:

```jsonc
// bh worktree add --bead <id> --preview --json  (read-only; nothing on disk changes)
{
  "op": "add",
  "hive": "github/org/repo",
  "bead": "bh-73rz.4",
  "branch": "wt/bead/issue/bh-73rz.4",
  "path": "/abs/path/to/the/worktree",
  "would": "create",          // "reuse" (dir already live) | "attach" (branch exists, no dir) | "create" (neither)
  "start_point": "main",      // only set when would == "create": the integration_base it would fork from
  "branch_exists": false,
  "path_exists": false,
  "init": [ /* the resolved worktrees.init + worktree_init rule list — {run, if_exists?, verify?} */ ]
}
```

```jsonc
// bh worktree add --bead <id> --json  (real, non-preview: worktree now exists)
{
  "op": "add",
  "hive": "github/org/repo",
  "bead": "bh-73rz.4",
  "branch": "wt/bead/issue/bh-73rz.4",
  "path": "/abs/path/to/the/worktree",
  "created": true
}
```

`bh work claim|assign --preview --json` add one field on top of the same base contract —
`identity`, the profile `claim`/`assign` would stamp into the worktree's git config:

```jsonc
{
  "op": "claim",                // or "assign"
  "hive": "github/org/repo",
  "bead": "bh-73rz.4",
  "branch": "wt/bead/issue/bh-73rz.4",
  "path": "/abs/path/to/the/worktree",
  "would": "create",
  "start_point": "main",
  "branch_exists": false,
  "path_exists": false,
  "init": [ /* … */ ],
  "identity": {
    "mode": "agent",             // "agent" (distinct stamped author + signing) | "supervised" (inherits git config)
    "name": "dev/orch",
    "email": "agents@example.dev",
    "signing_key": "",
    "sign": false
  }
}
```

`bh worktree status --json` emits a JSON **array** (not a single object — one worktree per
element) of `WtStatus` records: `hive`, `leaf`, `branch`, `path`, `bead_id`,
`classification`, `merged`, `dirty`, `safe` (see
[`bh worktree status` — classification pre-flight](#bh-worktree-status--classification-pre-flight)
for the `classification` enum and what `safe` gates).

`bh worktree list --json` is the bounded inventory contract for clients that need exact
worktree identities and counts rather than the legacy human table. It emits a versioned
`worktree list` envelope containing canonical `hive_id`, `bead_id`, `worktree_id`, branch,
path, stable classification `state`, and retention state for each item. `--hive` selects one
exact registered hive, `--state` filters one classification, and `--limit` is constrained to
1–200 (default 50); continue with the opaque `next_cursor` while `truncated` is true.

`coverage.state` is `complete`, `partial`, `stale`, or `unavailable`. `total` and the per-hive
`counts` are numeric only for complete source coverage; they are `null` otherwise, so source
failure can never look like a real zero. Pagination does not degrade coverage: totals are folded
over the complete filtered snapshot before the page is selected. `source_revision` scopes every
cursor, and changing either the source revision or filters requires restarting without a cursor.
Human `bh worktree list` output is unchanged.

`bh worktree rm --json` emits `{op: "rm", hive, path, removed: true}` on success (same
raise-on-failure contract as every other verb here — a non-zero exit means nothing was
removed, with the reason on stderr; there's no JSON error payload to parse).

`bh worktree path` has **no** `--json` flag, deliberately — it doesn't need one. Its entire
stdout contract *is already* the machine-readable form: on success it is **exactly** the
absolute path and nothing else (no progress lines, no trailing prose), so
`"$(bh worktree path --bead <id>)"` is already script-stable; a failure exits non-zero with
`✗ …` on stderr and empty stdout.

### Compat expectations: additive-only evolution

Every field documented above is part of the stable contract. Evolution of this JSON surface
is **additive only**:

- New fields may be added to any object (`add`/`preview`, the `identity` block, a
  `WtStatus` row) at any time — a driver **must** ignore unknown keys rather than fail on
  them (parse leniently: index by field name, never by exact key-set/ordinal position).
- Existing field **names and value types never change** (`would` stays one of
  `reuse`/`attach`/`create`, booleans stay booleans, `path` stays an absolute-path string).
- A field is never silently repurposed. If a genuinely breaking change is ever required, it
  ships as a new field alongside the old one (not a rewrite in place), with the old field
  deprecated in this doc before removal.
- `op` and `hive`/`bead`/`branch`/`path` are present on every one of these payloads
  (`add`/`preview` and the `claim`/`assign --preview` superset) — a driver can rely on that
  common core across the whole family without branching on which verb produced it.

## Claude Code sandbox (persistent mode)

This applies whenever the effective worktree root is outside the OS temp dir (`worktrees.ephemeral:
false`, a RAM-backed temp fallback, or the macOS default). A root under the OS temp dir is
already sandbox-writable — no grant is involved, and `bh hive init --claude` says so and writes
nothing.

In persistent mode the shadow root lives under `$HOME`, outside any project. Claude Code's
optional sandbox makes the project cwd and the session tmpdir writable but **not** `$HOME` —
so a sandboxed session can't create or use worktrees there until granted.

`bh hive init --claude` writes that grant: this hive's subtree
(`<root>/<provider>/<org>/<repo>`) into the hive clone's **`.claude/settings.local.json`**
(host-local — the path is machine-specific, so it stays out of the shared `settings.json`),
under both `sandbox.filesystem.allowWrite` (bash) and `permissions.additionalDirectories`
(tools). The file is added to `.git/info/exclude` best-effort so it doesn't show in
`git status`.

Caveat: a grant is read at **session start**, so it provisions *future* sandboxed sessions —
the session that first writes it isn't retroactively unblocked.

If `worktrees.root` / `$WS_WORKTREES` moves, each hive's grant goes stale; `bh doctor` flags
the drifted hives and the fix is to **re-run `bh hive init --claude`** in them — the writer
replaces the old entry rather than piling on.

### `--global` — one-time, coarser-grained alternative (bh-n0m7n)

`bh hive init --claude --global` is an **opt-in, more permissive** alternative to the per-hive
grant above: instead of one hive's own subtree, it grants the **whole shared `worktrees_root()`**
— every hive's worktrees on this machine, not just this one — in a **single entry**, written
once into the **global** `~/.claude/settings.json` (`config.claude_home()`, overridable with
`$BH_CLAUDE_HOME`) rather than this hive's project-local `.claude/settings.local.json`. Same
merge shape (`sandbox.filesystem.allowWrite` + `permissions.additionalDirectories`), so it
merges non-destructively into whatever the operator already has there.

**Blast-radius tradeoff, stated plainly:** any Claude Code session on this machine whose
sandbox reads this global grant gets write access to **every** hive's worktrees, not just the
one it's working in — a broader blast radius than the per-hive grant, traded for never having
to run `bh hive init --claude` again in a new hive. The **default stays per-hive** for exactly
this reason; `--global` is a deliberate, explicit opt-in for an operator who runs many hives
and has decided that tradeoff is worth it, not a replacement for the default.

The two shapes **coexist without conflict** — different files, no shared key — and
`bh hive ready -v`'s `sandbox grant` line reports **ok** for a hive covered by *either* one (a
current per-hive entry, or a current global entry), so a hive doesn't need both.

## Codex sandbox reachability (bh-rpzaj, bh-odulu, bh-n0m7n)

Codex's writable roots are set by however the `codex` binary was launched (a permission
profile / `config.toml`, or `--add-dir`). Codex's own **default** `workspace-write` sandbox
(no `--add-dir`) covers only its own cwd tree plus the OS temp dir
(`docs/spikes/bh-a7so.8-codex-empirical.md`, Evidence 8:
`sandbox: workspace-write [workdir, /tmp, $TMPDIR]`).

That means a worktree root outside the OS temp dir (`worktrees.ephemeral: false`, the macOS
default, or a RAM-backed temp fallback, e.g. under `~/.beadhive/worktrees`) sits outside a
Codex sub-agent's own default sandbox even though
`bh work assign`/`claim` (run by a human, an orchestrator, or Codex itself) can provision it
just fine — the worktree exists, the bead looks claimed, and then the same session's own
`apply_patch`/file-edit tool calls can't write into it.

### `bh hive init --codex` — the up-front grant (bh-odulu)

Unlike bh-rpzaj's original finding, Codex **does** have a grant-file mechanism bh can write —
`bh hive init --codex` is the Codex-native twin of `--claude`'s sandbox grant above, using the
exact same logic and granularity (`_sandbox_subtree`, `_replace_for_hive`, `_git_exclude`):
it writes this hive's own worktree subtree (`<root>/<provider>/<org>/<repo>`, never the whole
shared root) into a marked block in the hive clone's **`.codex/config.toml`**
(project-local, git-excluded — host-specific, just like `.claude/settings.local.json`), under
`[sandbox_workspace_write] writable_roots = [...]`. Re-running after `worktrees.path` moves
replaces the stale entry rather than piling on.

Empirically verified against the installed `codex` binary (codex-cli 0.147.0; see
`src/beadhive/hive.py`'s `_install_codex_sandbox_grant` comment block for the full method) —
including a correction after an initial false read (a reused scratch directory made a
project look untrusted-gate-free when it wasn't):

- Codex has a real per-project **trust gate**, but it's neither file-presence-based nor
  project-local: a brand-new project's `codex exec` defaults to `sandbox: read-only` **even
  when its own `.codex/config.toml` explicitly sets `sandbox_mode = "workspace-write"`** — an
  untrusted project's own config cannot self-elevate its own sandbox (otherwise any checked-
  out repo could ship a `.codex/config.toml` and escape). Trust instead lives in the
  **ambient** `~/.codex/config.toml`, under a `[projects."<absolute-checkout-path>"]` table
  with `trust_level = "trusted"` — written automatically (no interactive prompt) the first
  time that project is run with an explicit `-s workspace-write` (or `-c sandbox_mode=...`)
  override. That's the scriptable form of the trust step, but it lives in a shared,
  per-machine file covering every project the operator has ever run codex in — a bigger blast
  radius than a project-local grant, and out of `bh hive init --codex`'s scope. Treat it as a
  **manual prerequisite**, not something bh drives.
- In practice this is rarely a live blocker: a session that can't already write into its own
  checkout (untrusted → read-only) can't be driving `bh work claim`/editing files in it in the
  first place — so by the time an operator's Codex session is doing real AGF work in a hive,
  that hive's checkout is already a trusted project. Same "provisions future sessions, not
  this one" caveat Claude's own grant carries below.
- Once the checkout is trusted, `<repo>/.codex/config.toml` **does** load automatically for a
  plain `codex exec` (no `-s` needed) — confirmed via `sandbox_workspace_write.writable_roots`
  set there showing up appended to the run's `sandbox: workspace-write [...]` banner. Codex
  climbs from cwd to find `.codex/` the same way git finds `.git`.
- The correct key is `[sandbox_workspace_write] writable_roots = [...]`, **not** the beta
  `[permissions.<name>]` form — confirmed live, not assumed from docs.
- The writer sets only `writable_roots`, never `sandbox_mode`: once trusted, `codex exec`'s
  own default is already `workspace-write`, so the grant never overrides an operator's own
  `-s`/`sandbox_mode` choice (and setting it wouldn't help an untrusted project anyway, per
  the trust-gate finding above).
- Known no-op, not an error: if the operator's ambient config already opted into the newer
  `default_permissions`/`[permissions.<name>]` scheme, it's mutually exclusive with
  `sandbox_workspace_write` per Codex's own docs — the grant is silently dropped from the
  resolved sandbox banner rather than merged. Nothing bh can do about that from a
  project-local file.

`bh hive ready -v`'s `codex sandbox` line reports **ok** when a current grant for this hive is
present (even with the root outside cwd/$TMPDIR), **off** with an exact refresh command when a
grant exists but is stale (root moved since it was written), and otherwise falls back to the
cwd/$TMPDIR default-sandbox check below.

### `--global` — one-time, coarser-grained alternative (bh-n0m7n)

`bh hive init --codex --global` is the Codex twin of `--claude --global` above: instead of one
hive's own subtree, it grants the **whole shared `worktrees_root()`** — every hive's worktrees
on this machine — in a single `[sandbox_workspace_write] writable_roots` entry, written once
into the **global, ambient** `~/.codex/config.toml` (`config.codex_home()`, overridable with
`$BH_CODEX_HOME`) rather than this hive's project-local `.codex/config.toml`. Same managed-
marker splice as the per-hive writer, so it merges non-destructively into whatever the operator
already has there — including, notably, the very `[projects."<path>"]` trust records described
above, since a global grant now lives in the same file as they do.

**Blast-radius tradeoff, stated plainly:** any trusted Codex project on this machine whose
sandbox reads this global grant gets write access to every hive's worktrees, not just the one
it's working in. The **default stays per-hive**; `--global` is a deliberate opt-in.

**Does a global grant interact with the trust records living in the same file? Re-verified live**
(codex-cli 0.147.0, same `codex exec --skip-git-repo-check` / pre-auth-banner technique as
bh-odulu above, scratch `$CODEX_HOME` dirs only — no credentials or real ambient config touched):

- **No self-elevation, same as the per-hive grant:** a global `writable_roots` entry with no
  matching `[projects."<path>"]` trust record for the cwd still resolves `sandbox: read-only`.
  Living in the ambient file alongside the trust records does not exempt it from the same trust
  gate — a global grant only ever helps an **already-trusted** project.
- **Once trusted, it applies additively:** the banner shows
  `sandbox: workspace-write [workdir, /tmp, $TMPDIR, <the global root>]`, coexisting fine with
  the `[projects."<path>"]` table in the same file (different top-level TOML keys, no conflict).
- **Load-bearing gotcha — per-hive SHADOWS global, they do not merge:** with both a per-hive
  grant (this hive's own subtree) and a global grant (the whole root) present, the resolved
  sandbox carried **only the per-hive root** — Codex's config layering lets a project-local
  `[sandbox_workspace_write]` table (managed or hand-written) fully replace the ambient one
  rather than union with it. Practical consequence: a hive's own per-hive grant, once written,
  is what actually takes effect for that hive; the global grant only matters for a hive that has
  none of its own. A **stale** per-hive grant (wrong path after a `worktrees_root()` move) still
  shadows a global one that would otherwise have worked — `bh hive ready -v` reflects this: a
  stale per-hive grant reports **off** even when a valid global grant is also present, rather
  than silently reporting ok on the strength of the global one.

The two shapes still **coexist without conflict** — different files, no shared key, no
duplicate-TOML-key error — `bh hive ready -v`'s `codex sandbox` line just reports **ok** for
either shape independently (current per-hive wins first, current global is the fallback when no
per-hive entry exists at all).

### The remaining gap and its two defenses

A grant only takes effect on Codex's **next** launch (config is read at startup, not
mid-session — same limitation Claude's grant has) and depends on the operator's checkout
already being a trusted Codex project (see above). For any session that hasn't picked up a
current grant, two defenses cover the rest, because bh can only see half the picture:

- **`bh hive ready -v`** reports the `codex sandbox` line (advisory, never fails the gate)
  whenever `worktrees.ephemeral: false` and the configured `worktrees.path` sits outside
  cwd/$TMPDIR and no current grant is present.
- **`bh work assign` / `claim` / `worktree add`** refuse up front — before provisioning —
  whenever the invocation is **itself** running as one of Codex's own sandboxed tool calls
  (detected via `CODEX_SANDBOX_NETWORK_DISABLED`, which Codex sets on every command it runs
  inside its sandbox) and the target root is unreachable. This is the case that matters most
  in practice: a Codex-driven developer sub-agent calling `bh work claim <id>` itself, which
  is exactly when bh can tell. This fail-fast guard is unaffected by `--codex` — a grant only
  helps a *future* Codex launch, so this check still fires for the one still running without
  it.

**Recommended Codex workflow**, in order of preference:

1. **Check whether the effective root needs a grant.** The test is
   `worktrees_root_needs_grant`: it is keyed off where the root really resolves, not off
   `worktrees.ephemeral`. A root under the OS temp dir needs no grant (Codex's default sandbox
   covers it). But the default ephemeral root resolves to the disk root, outside the temp dir,
   on macOS (which purges temp) and on Linux hosts whose temp dir is RAM-backed (tmpfs), so
   there the default needs a grant — steps 3 or 4.
2. If persistent worktrees are required and you want no grant, **point `worktrees.path` under
   `$TMPDIR`** (still OS-temp, still covered by default) instead of under `$HOME`, subject to
   the same RAM-backed and macOS-purge rules.
3. Otherwise, run **`bh hive init --codex`** once (and again after any `worktrees.path`
   move) so future Codex launches in this hive pick up the grant automatically.
4. Or, **launch codex with `--add-dir <worktrees_root>`** (`bh worktree path` /
   `config.worktrees_root()` prints the exact root) every time, extending its sandbox to
   cover it explicitly — no config file, but has to be remembered on every launch.

What bh does **not** do: silently relocate a configured `worktrees.path` to make it Codex-
reachable (the `Expected` option `bh` did not take) — that would surprise operators who
picked a persistent path deliberately, and every other harness (Claude/opencode/a human
terminal) still uses that same root correctly. Fail fast with the exact fix instead. bh also
does **not** write or manage Codex's ambient per-project trust record
(`~/.codex/config.toml`'s `[projects."<path>"]`) — that's a manual, one-time-per-machine
prerequisite (see above), deliberately out of a project-local grant's scope.

## Non-goals

- **`safe.directory` / global git config:** not touched. Same-owner worktrees don't need it;
  the mise trust-collision pain is handled by the per-worktree `mise trust` rule. Add a
  `safe.directory` entry yourself only if an ownership error ever appears.
- **Branch base ref:** branches off the main clone's current `HEAD`.
- **No gastown coupling.** gastown's `polecats/` live *inside* a hive; this shadow tree is
  separate and non-conflicting (`--branch polecat/...` still works if you want that name).

The local-safe status and prune preview use the same classifier and measured JSON report
as local-reclaim; normal HQ-backed status/prune retain their existing behavior. Recovery
flags `--root`, `--repo`, `--base`, and `--targets-from` select exact local paths; `--hive`
requires HQ and is refused in recovery mode. Default inventory covers the configured
`BH_WORKTREES` root plus the bounded temporary and persistent Beadhive roots. Local Git
probes time out after five seconds without any network fetch or service startup. Reports
include a conservative exclusive allocated-byte estimate (external hardlinks and sparse holes
are excluded), observed filesystem availability, and Linux MemAvailable before/after;
concurrent host activity can change observed availability, so those deltas are not causal
guarantees. File removal does not stop CPU workers.

Disposable `.venv` leaf symlinks are unlinked without following their targets, including
interpreter and `lib64` links. A symlinked `.venv` root or traversed parent is refused.

Git omits FIFOs, sockets, and devices from its ordinary untracked/ignored listings, so
recovery also walks local nodes without following links or opening their contents. That
proof stops after 100,000 nodes or five seconds; unreadable or incomplete inventory keeps
the candidate. Nested mounts and nested Git repositories also stay protected.
