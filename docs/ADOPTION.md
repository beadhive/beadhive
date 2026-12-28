# Adoption — levels, and the four rungs

This is the **depth** axis: it works, so what can you add and what does it buy? It is not about
*how* you install `bh`, which is [INSTALL.md](../INSTALL.md).

**Start at level 0 and stay there unless you want something it does not do.** A level says how
much HQ you have. An HQ is an extra store that looks across repos and machines; one machine
needs none.

| Level | What you have | Rung | Who it is for |
|---|---|---|---|
| **0** | no HQ (the default) | 1 | everyone, at first |
| **1** | a local HQ, on this machine only | — | a feature asked for one |
| **2** | you joined an existing HQ as a bead frame | 4 | someone who runs that HQ gave you the details |
| **3** | you run your own shared HQ | 2 | advanced: you mean to operate it |

Agents do not move a user up a level on their own. Levels 2 and 3 start only when the user says
"I'm joining an existing HQ as a bead frame" or "I'm setting up an HQ". Never guess an HQ
address. Beadhive's own HQ is private and is not for users.

**Rung 3, the managed toolchain, is not a level.** It is about tool *integrity*, not reach. Take
it at any time, or never.

| Rung | Shape | Buys | Costs |
|---|---|---|---|
| **1** | one machine, no HQ | the whole loop on your repos | no second machine |
| **2** | your HQ has a remote | backup of the HQ, shared fleet settings | a private repo, and a push discipline |
| **3** | the managed toolchain (nix) | four driven tools, pinned together | root for the nix install; ~130s, 2–3 GB cold |
| **4** | a Linux executor in the fleet | a machine that keeps working while you sleep | Git remote or central config; a VM to run |

---

<a id="rung-1--one-laptop-local-only"></a> <!-- markdownlint-disable-line MD033 -->

## Level 0 — one machine, no HQ (rung 1)

This is where everyone starts, and it is complete.

```sh
bh config init                              # scaffold ~/.beadhive
bh mcp install                              # Claude Code: claude mcp add bh --scope user
bh hive onboard <provider>/<org>/<repo>     # zero-footprint by default
bh work ready
```

**Buys.** The whole loop (plan, dispatch, review, merge) on your repos, on one machine. Each
repo's beads travel with that repo's own git remote.

**You are here if** you never set up or joined an HQ.

---

## Level 1 — a local HQ

Only when you want one, for example to keep `bh escalate` messages or file work that is not about
one repo.

```sh
bh hq init      # a store on this machine only: no GitHub repo, no server
```

With no remote set, this contacts no network. **Costs.** No backup of that HQ.

```sh
bh hq status    # "has no remote configured" → level 1
```

`just local-install posture=laptop`, from a checkout of this repo, installs a level 1 machine.

---

<a id="level-2"></a> <!-- markdownlint-disable-line MD033 -->

## Level 2 — join an existing HQ as a bead frame (rung 4)

Only when someone who runs an HQ gave you its details, or you are adding your own second machine
to the HQ you run. See **[Join an existing HQ](JOIN-HQ.md)**. The roles and limits are under
[rung 4](#rung-4--a-linux-executor-adopted-into-hq) below.

<a id="rung-2--hq-remote-backup-and-more-than-one-repo"></a> <!-- markdownlint-disable-line MD033 -->

## Level 3 (rung 2) — your own shared HQ: a remote

Advanced and optional. Start only when you mean to operate an HQ ("I'm setting up an HQ"). More
than one repo does not need it. [HQ.md](HQ.md) is the page for running one.

Create an empty **private** repo for HQ under your account or org, then:

```sh
bh hq init --create     # or wire hq.remote yourself, then:
bh hq push              # publishes the Git and HQ Beads halves; needs a wired remote
bh hq status            # read-only ahead/behind for the Git and HQ Beads halves
```

With a remote wired, these work across your hives:

```sh
bh hive onboard <provider>/<org>/<repo>   # …and repeat
bh sync                                   # hydrate the cross-hive aggregate
bh hub bd ready                           # one ready list across every hive
bh hub intake                             # fleet-wide untriaged inbox
```

**Buys.** A durable backup of the Git HQ repository and its HQ-origin Beads database, the
cross-repo aggregate view, and the precondition for the Git-mode rung 4 path. `bh hq push` does
not rebuild the aggregate; run `bh sync` for the per-host hub view. Central Dolt config is a
separate fleet-configuration mode and does not require this Git remote for config reads.

**Costs.** A private repo, and a push discipline — `bh hq push` is not automatic unless the host
daemon's opt-in `hq.sync.enabled` timer publishes HQ's Beads state for you (the git half stays
manual).

**Related.** `bh backup usage` for what the three backup roots are consuming;
`bh hq restore --list` for what a pre-push snapshot can get you back.

**You are here if:**

```sh
bh hq status    # prints git + dolt ahead/behind instead of "no remote configured"
```

---

<a id="rung-3--the-managed-toolchain"></a> <!-- markdownlint-disable-line MD033 -->

## Rung 3 — the managed toolchain (any level)

**Orthogonal to rung 2 — take it in any order, or skip it.** This rung is not about reach at
all. `bh` drives four other tools — `bd`, `dolt`, `gh` and `git-workspace` — and this is the
rung where they are installed and **version-pinned together** by `flake.lock`, rather than
being whatever the machine happened to have.

Starting from nothing, this is [INSTALL.md's managed path](../INSTALL.md#second-path-the-nix-flake-managed)
— it carries the nix installer (needs root: a system daemon, and an APFS volume on macOS) and
the pinned flake reference. One source for that, not two.

If you already have `bh`, the shortcut needs no checkout and no flake reference:

```sh
bh setup toolchain    # installs bd, dolt, gh, git-workspace from the pinned flake
bh --version          # after any reinstall: must print the released version, not exit 0
bh setup check        # 4 of 4 — that is the whole point of this rung
```

**Buys.** `bh setup check` at **4 of 4**, pinned, reproducible. No hand-installing `bd` from
HEAD and discovering six weeks later that your machine and your VM disagree.

**Costs.** Root for the nix install; ~130 seconds and 2–3 GB cold (measured, Apple Silicon),
almost all of it download rather than compilation.

**Not available on.** Intel macOS, which is not a supported platform (it is also gone from
nixpkgs, so there is no managed path there at all). Linux arm64 evaluates but has not been run in anger.

**Coming from ad-hoc PyPI.** [UPGRADING.md's "Ad-hoc PyPI → the managed
path"](UPGRADING.md#ad-hoc-pypi--the-managed-path-any-version) is the ordered migration, and
`bh doctor` detects the legacy install plane and says so.

**You are here if:**

```sh
bh setup check    # 4 of 4 → rung 3. Anything less is an unmanaged toolchain.
```

---

<a id="rung-4--a-linux-executor-adopted-into-hq"></a> <!-- markdownlint-disable-line MD033 -->

## Rung 4 — a Linux executor, joined to the fleet (level 2)

The laptop stops executing and starts supervising. In Git config mode, the new host joins by
cloning HQ from its remote, so that route requires rung 2. In SQL config mode, the host attaches
to the committed central config snapshot from HOST-local TLS/trust metadata and broker references;
it does not need an HQ checkout or HQ GitHub credential. Source repository permissions still
follow the configured provider. See [frame fleet membership and HQ modes](FRAME-FLEET-MEMBERSHIP.md)
and the [config cutover runbook](design/dolt-hq-config-migration-runbook.md).

The summary and the decision tables are below; the step-by-step walkthrough lives in
[ONBOARDING.md's "Adding a second machine"](ONBOARDING.md#adding-a-second-machine--the-daily-driver-stays-hq),
and is not repeated here. Read this rung to decide *whether* and *with which role*; read that
section to actually do it.

On the VM, with `bh` installed:

```sh
bh config init
bh config set hq.remote <owner>/<repo>   # the HQ's address; see JOIN-HQ.md. Never guessed
bh host provision --role executor        # provisions against the selected HQ config mode
```

From a checkout, `just local-install posture=host` runs the same path unattended with the
shipped [`docs/examples/host-provision.yaml`](examples/host-provision.yaml) plan. It defaults to
the `executor` role, clones all registered hives, and adopts no primary leases. The plan needs
the HQ's address: set `hq.remote` in the plan or in your config, or it refuses. Copy and edit the
example, then pass `answers=/path/to/plan.yaml`, when this host needs a different role, a narrower
set of hives, or explicit lease adoption. The answers plan is distinct from
`~/.beadhive/host.yaml`, which is machine identity created by `bh config init` and is not a
provisioning plan.

### Roles — one axis

A role says **how readily and how long a host holds a hive's host lease**. That is the whole
axis; it is not a permission grade.

| Role | Tenure | For |
|---|---|---|
| `executor` | 4× the lease TTL (2h on the 30-minute default) | an always-on machine that owns repos; the mature shape is one per repo |
| `transient` | baseline TTL, releases on exit | CI-runner shaped — spun up per task |
| `viewer` | **never primary, by definition** | human laptops. Cannot claim, submit or merge; `bh host lease adopt` refuses before touching either remote |

```sh
bh host list                       # every host, with role and staleness
bh host list --lease-hive <hive>   # who holds that hive's lease
bh host lease adopt <hive>         # become primary: fence the remote, then lease it in HQ
bh host lease release <hive>       # or --all
```

### Filing is not executing

The split that makes the shape work — and the reason a `viewer` laptop is still useful. A
**top-level** bead gets a randomly minted id, so two hosts filing at once merge as an additive
union; a `--parent` child comes from a per-parent counter, and two hosts allocating one
concurrently mint the *same* id. That is where the line is drawn:

| Any host, no lease needed | Requires the hive's lease |
|---|---|
| `bh bd create` — a new **top-level** bead | `claim`, `assign`, `submit`, `merge` |
| every read: `ready`, `list`, `show`, `brief`, `sync` | `bh plan file`, and any `--parent` create |
| **reading the store**: `bd dolt pull` / `fetch` / `status` | publishing via managed `bh hive sync remotes --push` |
| | `bd dolt remote add` / `remove` |

### Not finished yet

- Managed publication has a sequenced epoch-fence CAS, but current bd prevents atomicity and
  raw `bd dolt push` bypasses bh; `bh doctor` reports this degraded posture — `bh-tfapu`.
- A provisioned host cannot run an agent seat until provision installs the plugin — `bh-tx2hp`.
- The recorded file-here / execute-there run used raw `bd dolt push`; rerun `bh-i7ws9` through
  managed sync and verify signed code plus stale/adversarial refusal before treating it as the
  safe multi-host E2E.

**Buys.** A machine that executes while your laptop sleeps, with one owner of execution per
hive and everyone else still able to file into it.

**Costs.** Rung 2 first, a VM to keep running, and one lease decision per hive.

**You are here if:**

```sh
bh host list    # two hosts, neither stale. One host means you have not reached rung 4.
```

---

## See also

**Before you add a section to one of these, read the axis.** Four documents cover overlapping
ground, and they stay separate only because each owns exactly one axis and **links** rather
than summarises across them. A section in the wrong file is how they start growing their own
copies of each other.

| Doc | Axis | The question it answers |
|---|---|---|
| [INSTALL.md](../INSTALL.md) | **route** | how do I get `bh` onto this machine? |
| [ONBOARDING.md](ONBOARDING.md) | **phase** | I am at this starting situation; what do I do next? |
| [UPGRADING.md](UPGRADING.md) | **migration** | I am on an old version or route; how do I move? |
| **ADOPTION.md** (this doc) | **depth** | it works; what is the next rung and what does it buy? |

Reference, once you know which rung you are on:

- [HQ.md](HQ.md) — what Factory HQ is and what it stores (levels 1 and 3).
- [JOIN-HQ.md](JOIN-HQ.md) — joining an HQ as a bead frame (level 2).
- [HIVES.md](HIVES.md) — onboarding, hive kinds, prefix and identity derivation.
- [WORK.md](WORK.md) — `bh work`, the bead lifecycle driver you get from level 0 onward.
