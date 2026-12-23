# ADR: Retire the isolation fence — testcontainers, the remaining keys on GHA, a container fence

**Status:** Accepted 2026-12-22 (operator, partial GO). Amendment CF stays Proposed (decisions 2
and 3 are deferred to CF). Nothing in it is published or filed yet.
**Date:** 2026-12-22
**Bead:** `bh-1ln07x`, the decision bead of epic `bh-ozhgz0`. **Seed:** `bh-6kgf7j` (operator
direction 2026-12-22: stop extending the home-grown fence; move its work to GitHub Actions
and/or testcontainers).
**Evidence:**

- [`bh-b7lqh1` — testcontainers for the Dolt fixtures](../spikes/bh-b7lqh1-testcontainers-dolt-fixtures.md)
  (direction B; verdict partial GO)
- [`bh-9ch7do` — the remaining keys on GHA](../spikes/bh-9ch7do-remaining-keys-on-gha.md)
  (direction A; verdict GO, partial)
- [`bh-m9a3wo` — a container fence adapter](../spikes/bh-m9a3wo-container-fence-adapter.md)
  (direction C; verdict GO, partial, with drafted Amendment CF)

**Amends, if accepted:** nothing directly. Section 7 of the
[remote verdict trust ADR](remote-verdict-trust-adr.md) changes only through
[Amendment CF](#proposed-amendment-cf-to-trust-adr-section-7), written below as a proposal for
the operator to accept. That ADR is not edited by this bead.

> **Scope of this bead.** It records the decision and stops. It does not run `/bh:replan`, files
> no implementation bead, does not close `bh-6kgf7j` and changes no product code, config, routing
> or slot. The dispatcher reports to the operator first; the replan and the close of `bh-6kgf7j`
> follow the operator's answer. So `bh-1ln07x`'s fourth acceptance criterion ("`/bh:replan` has
> filed the implementation molecule linked to this epic, and `bh-6kgf7j` is closed as
> superseded") is **open, pending the operator**; the other three are met by this document.

## Decision summary

**Partial GO.** Three parts proceed (A after a precondition), one part is held, and two parts are
a NO-GO for now (A' and C3).

| Part | Verdict | Proceeds as |
|---|---|---|
| A. Route `packages`, `bd-cli`, `hq-storage`, `demos` to `gh-actions` | **GO**, after large-job headroom (`bh-2dtg2c`, epic `bh-cl7bri`) | one operator-published routing change (below) |
| A'. Route `docs` | **NO-GO** | `docs` stays on `factory-local` |
| B. Dolt fixtures in testcontainers (per-worker shape) | **GO for unfenced runs**; SIGKILL acceptance not met | test-harness molecule; `bd serve` containment is a named gap |
| C1. Mechanism spelling `container-<runtime>` + config validator refusing colon names | **GO now** for the validator refusal; the section 7 spelling goes with CF | small product change; only the validator half is independent of CF |
| C2. Container fence adapter for the GHA validator | **GO, held** on Amendment CF and on the operator accepting a net extension of `scripts/isolation.py` | after both answers: the front-door pass-through on main first, then the adapter, a GH1 rerun, then the allow-list |
| C3. Retire the bwrap adapter on the factory | **NO-GO for now** | the factory keeps a local fence (see the fate of `scripts/isolation.py`) |

## Context

The isolation fence is `scripts/isolation.py` (the isolation-runner port and its `bwrap` and
`none` adapters; `scripts/hermetic.sh` is a shim) behind the front door `scripts/isolate`. It
leaks its `bh-hermetic-*` scratch under `TMPDIR`, which is tmpfs (RAM) on the factory. On
2026-12-22, 12 leaked directories held about 9 GB on a 47 GB host with no swap; an OOM on
2026-12-21 22:41 UTC killed a coordinator session and its dispatchers. The two leak paths are
read-only trees that `dolt sql-server` tests leave (`Fence.cleanup_once` cannot remove them) and
SIGKILLed runs that skip cleanup.

The fence matters in three places:

1. **Local keys on the factory.** Hive `bh` routes `stateful`, `integration`, `root-composition`
   and `rust` to `gh-actions`. `docs`, `packages`, `bd-cli`, `hq-storage` and `demos` run on
   `factory-local`; four of them under the fence.
2. **The GHA validator.** `validate-dispatch.yml` runs fenced keys inside the validator's own
   bwrap fence. Trust ADR section 7 makes a fence proof a condition of acceptance, and F1 makes
   that proof the validator's.
3. **Dolt-backed fixtures.** `tests/harness/server_store.py` and `tests/harness/hive.py` start
   one `dolt sql-server` per store. Their trees and orphaned servers are what leak.

The operator's direction rules out hardening the fence's cleanup or adding a scratch sweeper.
Three spikes ran to find what can replace it. This ADR weighs them.

## Decision

### 1. Fixtures: Dolt in testcontainers, per-worker shape (`bh-b7lqh1`)

**Approach.** A container store backend in the test harness, behind the surface the spike
prototype patched, so no consuming test module changes. `bd` reaches the containerised
`dolt sql-server` in external-server mode: `bd init --server --external` writes
`.beads/metadata.json` (`dolt_mode: server`, `dolt_server_host`, `dolt_server_port`,
`dolt_database`) per store, and every `bd -C <store>` call — harness, product and `bd serve`
alike — follows that file whatever its environment. `BEADS_DOLT_AUTO_START=0` makes a missed
store fail closed instead of starting a host server. Stores are copied inside one server with
`CALL DOLT_BACKUP('restore', …)` from a template backup moved with `get_archive` /
`put_archive`, never a bind mount, so no root-owned file lands on the host.

**Isolation shape: one container per xdist worker, one database per test** (chosen); one
container per store is rejected on cost. Measured (spike Evidence 4, 6, 8, 9, 13):

| Measure | tc-per-worker | Baseline unfenced | Baseline fenced (gate) |
|---|---|---|---|
| Factory, 82-test store-path sample, wall | 115.9-119.7 s | 110.6-110.9 s (+4-8 %) | 121.5-126.4 s (−1-8 %) |
| Factory, same sample, peak memory (host RSS + container) | 1765-1791 MB | 1912-1944 MB | 1869-2021 MB |
| Factory, hive-path sample (5 tests), wall | 72.0-74.8 s | 66.3-67.2 s (+7-13 %) | 70.2-71.9 s (+0-7 %) |
| GHA `ubuntu-24.04`, store-path sample, wall / peak | 96.8 s / 1888 MB | 103.6 s / 1985 MB | 97.2 s / 1847 MB |
| `TMPDIR` left, normal exit (factory) | 32 MB (pytest `basetemp`) | 256 MB | 0 |
| `TMPDIR` left after SIGKILL (factory) | under 7 MB | 95.6 MB | 67.1 MB |
| Host `dolt sql-server` at peak | 0 | 5 | 5 |
| Per-store acquire / release | 0.12-0.15 s / 0.03 s | — | — |
| Containers reaped by Ryuk after SIGKILL | 11 of 12 kill runs, about 12 s | — | — |

The per-store shape cost +70 % wall (188.0 s) and is rejected.

**The named gap: `bd serve` and `bd db-proxy-child` survive SIGKILL.** Both are host processes.
`bd serve` is spawned on the host by the Beads client's owner, and it fork+execs a detached
`bd db-proxy-child` with `--idle-timeout -1ns`. One pair (about 190 MB RSS) was still alive
132 s after a kill on the store path and 72 s after on the hive path. Ryuk cannot see host
processes, so moving Dolt into a container neither causes nor fixes this. `bh-6kgf7j`'s
acceptance row reads, in full: "A test run killed with SIGKILL | its containers are reaped;
nothing is left in /tmp". It is **not met** by containers alone, on either half. Containers:
Ryuk reaped them in 11 of 12 container kill runs, not 12. `/tmp`: a killed container run still
left 6.7 MB and 2.1 MB in its private `TMPDIR` on the factory (3.3 MB on GHA, 2.2 MB on the hive
path), less than the 67.1 MB the fenced baseline left but not nothing, and the surviving
`bd serve` pair is left as well. The containment options for `bd serve`, cheapest first, are the
spike's Recommendation 3: a parent-death signal on `bd serve` set by a test-lane wrapper named by
`BH_TEST_BD` (it reaches `bd serve` but not the detached proxy, because `PR_SET_PDEATHSIG` is
not inherited across `fork` and fires on the spawning thread's exit), plus an upstream ask for a
proxy that exits with its service; or `bd serve` inside the Dolt container; or keeping the
API-route tests on the fenced path until one lands. A pid-file sweep of proxies is ruled out by
the operator's direction.

**The named work: `tests/harness/hive.py`'s server-mode routing.** `make_hive(stores=...)`
(behind `server_hives`) copies a template's `.beads` with its own `_clone_beads_template` and
never calls `acquire`; `_serve` and `Stores.adopt` take the copy as it is. The backend must
provision there too, or `make_hive` must go through `acquire`; otherwise every `server_hives`
test fails at `ServerStore.start`. The spike proved this only after patching
`_clone_beads_template` (Evidence 13). Two conformance modules that use `shared_bd_hive`
(`BdHive` runs its own `bd init --server` in product conformance code) and modules that call
`bd init --server` themselves are outside the surface: a separate item. Six of the 16
`server_store` consumers were not run.

**Testcontainers cannot run inside any fence.** Both the bwrap fence and the container fence
hide the container-runtime socket, because a process that reaches it controls the host
(`bh-m9a3wo` Evidence 5, 8). So the backend serves **unfenced runs only** — a developer's
`uv run pytest`, and any unfenced lane. A fenced key (the `integration` key, on GHA or on a
factory fallback) keeps today's host servers inside the fence until validator-started sidecars
exist (section 3, Amendment CF's fixtures bullet). The selection must be explicit, never a
silent skip and never a silent host fallback: inside the fence marker, host servers (today);
outside the fence with Docker answering, containers; outside the fence without Docker, the
skip with a reason the spike verified on the factory. Whether the integration key should later
run its fixtures as sidecars, and so leave the fence's scratch entirely, is part C's later work.

**B does nothing for the `bh-hermetic-*` leak.** That scratch is the fence's own
(`create_scratch`), so only fenced runs leave it, and B serves unfenced runs only. What B changes
is the unfenced run: what it leaves under its `TMPDIR` on a normal exit falls from 256 MB to
32 MB (pytest's `basetemp`; the Dolt data stays in the containers), and it starts no host
`dolt sql-server`. A fenced run, on the factory or on GHA, keeps today's host servers and today's
scratch.

**Exposure.** B makes the Docker socket a prerequisite of the Dolt-backed tests. A process that
reaches it controls the host (it can start a privileged container), so every unfenced test run
that uses the backend runs candidate code with root-equivalent access. On the factory that access
exists today (the user `bees` is in group `docker`, and the socket is `root:docker` mode `0660`);
B turns it from incidental into required. The Dolt container lets `root` in with no password from
any host (`DOLT_ROOT_HOST=%`, because published-port traffic arrives from the bridge gateway); the
port is published on `127.0.0.1` only, so it is reachable as today's bd-started servers are.
testcontainers publishes Ryuk's control port (8080) on all interfaces by default; the
implementation should bind it to loopback (spike Evidence 12).

**Ryuk backstop.** Ryuk missed one Dolt container in 12 container kill runs (GHA run 1,
unexplained). This ADR does **not** add a sweep. Ryuk is the primary reaper; a leftover
labelled container sits on the Docker root, which is disk on both hosts, not tmpfs. Whether to
add a run-start `docker rm -f` of labelled containers whose session is dead is listed as an
operator decision, because it is the kind of cleanup `bh-6kgf7j` moves away from even though it
would not touch the fence's tmpfs scratch.

### 2. Key routing: four keys to GHA, `docs` stays local (`bh-9ch7do`)

**What the spike showed.** All five keys ran on GHA twice (runs 51155224238 and 51156215522) and
were accepted at `submit` and `merge` by the factory's own trust code, all 19 checks: run 1 against
the live config and against the draft, run 2 against the draft only. `packages`, `bd-cli` and
`hq-storage` already have production `finish-exact` acceptances (run 49759545432, 2026-12-16).
`demos` runs only at `release` and `push-main`; no `release-exact` acceptance of it has been
observed. The trust entry `work.validation_trust.gh-actions` already accepts all five keys;
**routing alone keeps them local.**

| Key | GHA job (run 1 / run 2) | Local p50 / p90 | Local peak RSS p50 | Fenced locally today |
|---|---|---|---|---|
| `docs` | 48 s / 60 s | 25 s / 31 s | 0.3 GB | no |
| `packages` | 97 s / 105 s | 72 s / 91 s | 1.0 GB | yes |
| `bd-cli` | 102 s / 76 s | 55 s / 64 s | 1.2 GB | yes |
| `hq-storage` | 63 s / 64 s | 32 s / 39 s | 0.5 GB | yes |
| `demos` | 140 s / 117 s | 193 s / 212 s | 0.5 GB | yes |

The whole five-key run took 163-180 s, not counting the router's dispatch lookup and poll gap
(up to 60 s at `submit` and `merge`), which were not measured. `bh work check` on a
packages-touching change goes from about 75 s locally to about 3-4 minutes remotely, about 2-3
minutes more per check. Routing config cannot keep `check` local while `submit` routes: `check`
lands in the `submit` column (`landing_boundary.SUBMIT_PHASES`, row 3) and is routed like it. The
only per-phase escape is a repository change, not config: a `check-subset-<key>` justfile recipe
(`bh-xx29pj`, today only `rust` has one), which runs locally at `check`, under the local fence
again if it fences as the key's own recipe does. Dropping a key from the `check` profile removes its
`check` signal instead. On public `beadhive/beadhive`, standard GitHub-hosted runners bill no
minutes, so the routed keys cost wall time and pool slots, not money.

**The routing change the operator publishes.** Add `packages`, `bd-cli`, `hq-storage` and
`demos` to the `gh-actions` entry's `accepts.keys`; every other field is the live value. The
draft passed every gate-time check (`bh config validate`'s functions, `bh doctor`'s routing
section, the router's `static_problems`): 0 new problems. On the fleet publisher:

```sh
BH_HQ_ROUTE=sql bh config set --scope fleet hives.bh.work.validation_routing.backends '[{"name":"gh-actions","type":"gh-actions","repository":"beadhive/beadhive","dispatch":"main-with-input","max_parallel":20,"accepts":{"keys":["stateful","integration","root-composition","rust","packages","bd-cli","hq-storage","demos"]},"shards":{"stateful":6,"integration":8}},{"name":"factory-local","type":"local"}]' --json
```

Then the publisher's usual authority rebind, `bh config validate`, and
`bh doctor --json | jq '.validation_routing'`. Rollback restores the four heavy keys:

```sh
BH_HQ_ROUTE=sql bh config set --scope fleet hives.bh.work.validation_routing.backends '[{"name":"gh-actions","type":"gh-actions","repository":"beadhive/beadhive","dispatch":"main-with-input","max_parallel":20,"accepts":{"keys":["stateful","integration","root-composition","rust"]},"shards":{"stateful":6,"integration":8}},{"name":"factory-local","type":"local"}]' --json
```

The full values are in `docs/spikes/artifacts/bh-9ch7do/draft-routing.json` and
`current-routing.json`. The spike did not run the `bh config set` path itself, because it
publishes.

**`docs` stays local.** It runs without the fence on the factory, so routing it does nothing for
this goal; it is 25 s locally against a 48-60 s job and would take a runner slot at every check
and submit. It is proven to route (`draft-routing-5keys.json`) if the operator wants it anyway.

**The capacity caveat: 22 against 20.** GitHub Free's account-wide limit is 20 concurrent jobs,
and the checker refuses `max_parallel` above 20. The router charges `shards + 1` per sharded key,
else 1, in catalog order. A cold `release-exact` (every key pending) charges 18 jobs today and
**22 under the draft**, so the last keys in catalog order fall to `factory-local`: `demos`
(fenced) and `rust` (unfenced, but 9-15 minutes locally); with `docs` also routed, `hq-storage`
too. A typical release charges 19 and fits. These are the gate's own charges only: jobs of other
workflows (`release.yml`, for example) count against the same account-wide 20, and the router
does not see them today (account-aware capacity is `bh-c6kfhu`). So the typical release's
margin is one job at best, and less while another workflow runs. The wider risk is pool
contention (`bh-cl7bri`): a burst of light-key checks can fill the pool and push `stateful` or
`integration` back to the factory, where they run fenced at a local peak p50 of 11 GB and
12.5 GB — worse for this epic than leaving the light keys local. **The routing change is
therefore published with or after large-job headroom**, not before. No bead delivers that
headroom yet: it is `bh-2dtg2c` (the strategy port and the v1 large-first-with-headroom
strategy) in epic `bh-cl7bri`, which is open, and `bh-2dtg2c` waits on `bh-l1znl2`, `bh-c6kfhu`
(itself behind a human gate), `bh-m07hhh`, `bh-ni1cxc` and epic `bh-iakig3`; the epic's own ADR
`bh-v5nsn2` is behind a human gate as well. So part A waits on epic `bh-cl7bri`, unless the
operator publishes earlier and accepts the contention risk.

**What still runs fenced on the factory with every key routed.** The stateful probe
(`just stateful-probe`, never routed by code; 35 runs since 2026-12-15); every fallback — a
decided remote red under `on_remote_red: local`, and an unhealthy, refused, timed-out or
over-capacity remote; and the columns that never accept a remote verdict, `union`, `postland`
and `molecule`, plus the plain `finish` a failed `finish-exact` falls back to. So part A alone
does not deliver "no fenced key on the factory". Amendment RR's `on_remote_red_keys: fail` for
the four keys would remove the red fallback for them; it is a global trust change, was not
proven by any spike, and stays the operator's choice.

### 3. The container fence mechanism (`bh-m9a3wo`)

**What the spike showed.** A `docker run` built from the gate profile — `--network none`,
`--read-only`, `--cap-drop ALL`, `--security-opt no-new-privileges`, the caller's uid, read-only
binds of `/usr`, `/opt`, `/nix` and a few `/etc` files, a tmpfs `$HOME`, the checkout writable with
`.git` and `.beads` read-only, an anonymous volume at `/tmp`, environment by name only, an image
pinned by digest — holds all four section 7 checks on a GitHub-hosted runner, asserted by the port's
own probe script in a container built from the command's own arguments. Each check fails when its
one property is removed. Rootless Podman holds them too. Every F1 containment fact probed held, most
of them by construction (no runtime socket, nothing under `/run`, the proof directory and the
runner's file-command files absent), the rest by the run's flags (all capabilities zero,
`NoNewPrivs: 1`), and `docker inspect` records the fence a second time. One probe did not come back
clean, and it is not the container's: a planted `BH_SPIKE_PLANTED_SECRET` reached the command,
because the `gate` profile passes the whole `BH_` prefix and that name is not in `unset_env`; bwrap
passes it identically (spike Evidence 5). Start-up cost is 0.086-0.092 s per container on GHA (bwrap
0.064 s) and 0.44-0.47 s on the factory (bwrap 0.18 s).

**What it cannot hold.** G13, die-with-parent: a SIGKILLed client leaves the container and its
scratch volume running, under Docker and Podman alike. On GHA the ephemeral runner bounds it; on
a long-lived host nothing does. And a fenced key cannot start containers, so testcontainers-backed
fixtures cannot run inside it; a validator-started sidecar whose network namespace the key's
container joins keeps `network_closed` (spike Evidence 8).

**Three enablers the spike found, all small:** the spelling `container-<runtime>` (a colon is
refused by the port, the verdict reader and the schema, while the config validator accepts it,
so an allow-listed `container:docker` could never count); a front-door pass-through for an
outer fence (nested bwrap cannot start in the container, and `BH_ISOLATION=none` prints
`hermetic: DISABLED`, which forces `unfenced`); and a new validator digest for the adapter
module.

**Mechanism.** The validator's fence on GHA becomes the container adapter, selected explicitly
with no fallback, under the proposed Amendment CF below. The factory is a separate question
(section 4). Mechanism names: `container-docker`, `container-podman`. CF amends Amendment F1,
and **F1 is itself still Proposed** (trust ADR section 7, "Status: Proposed"), so CF can be
accepted only with or after F1; accepting CF alone would amend text that is not in force.

**Staging hazard: the validator is main's, the front door is the candidate's.**
`validate-dispatch.yml` runs the validator from `github.workflow_sha` (main) and every command of a
key from the candidate's tree, the candidate's own `scripts/isolate` included. If main's validator
switches to the container while a candidate's front door has no pass-through, that front door tries
nested bwrap and exits 1 (spike Evidence 7), so the key goes red and falls back to a fenced local
run on the factory (`on_remote_red: local`). Amendment RR's `fail` would not change that: for every
fenced key but `demos` a red with no failing test case is never decided (RR item 8; this assumes
each of those keys expects JUnit, confirmed for `packages`, `bd-cli` and `hq-storage`, not for
`root-composition`), and `demos` is
in none of the `submit`, `merge` or `finish` profiles, the only columns RR applies to (RR.4). That
is the opposite of this epic's aim. `BH_ISOLATION=none` is no workaround: it prints
`hermetic: DISABLED`, which forces `unfenced`. So the pass-through must land on main **before** the
switch, be harmless under today's bwrap validator (it lands while that validator is live), reach
every in-flight tree that will be validated (each epic container refreshed from main, and the bead
branches forked from them, including open bead branches resumed or refreshed after it), and the GH1
rerun that clears the switch must use a candidate that has it.

### 4. The fate of `scripts/isolation.py`

The duty table below follows `bh-m9a3wo` Evidence 12, with the two guarantees it left out
(G16, G20) added. "Port" means the duty is runtime-agnostic and stays in the module.

| # | Duty | After the move | On the factory |
|---|---|---|---|
| 1 | Front door, profile file, exit 125 before the command | port: stays; selects the container adapter | stays |
| 2 | Adapter selection; loud unfenced paths G18, G19 | port: stays; `container` is already reserved (`ADAPTER_NAMES` in `scripts/isolation.py`; `BH_ISOLATION=container` is refused as not implemented yet), so it gains the implementation and the outer-fence pass-through | stays |
| 3 | Env allow-list G17 (also read by `validation_key_runner` for unfenced steps) | port: stays; the container passes names by `-e NAME` | stays |
| 4 | Scratch root `bh-hermetic-*`, write check, removal once (G9, G15) | GHA: an anonymous volume removed by the daemon; the runner discards the rest | stays with bwrap and `none`; the leak goes with them |
| 5 | Fence variables `HOME`, `TMPDIR`, `XDG_RUNTIME_DIR` | port: stays | stays |
| 6 | Fence marker, `inside_fence` | port: stays; the container adapter sets it | stays |
| 7 | The bwrap argv (G1-G8, G10, G11, G21) | GHA: the container argv | stays where bwrap stays |
| 8 | Cache-locality helper | GHA: dropped (already off in the validator) | local performance only |
| 9 | The fence proof: probe script, parser, `fence_proof`, leg merge | port: stays, reused verbatim | stays |
| 9a | Refusing a writable proof path (`writable_proof_bind`) | **rebuilt** for the container: today it parses bwrap `--bind` argv | stays for bwrap |
| 10 | Naming the mechanism (`fence_mechanism_of`) | GHA: `container-<runtime>` | stays where bwrap stays |
| 11 | Signal teardown, bounded escalation (G14) | container adapter, smaller: remove the container, die by the signal | stays |
| 12 | PID namespace, subreaper (G12) | container (its PID namespace) | stays where bwrap stays |
| 13 | Die with the parent (G13) | **not held by a container**; on GHA the runner bounds it | **still needed** |
| 14 | Private `/run`, masked sockets, new session (F1) | container, by construction | stays where bwrap stays |
| 15 | Read-only `.git`, `.beads`, common dir (G3, G4) | container, as read-only binds | stays (a profile field) |
| 16 | `bwrap_usable` (nesting tests skip by capability) | port: stays while bwrap does | stays |
| 17 | The validator's fence and the setup's download containment | container adapter, explicit, no fallback | — |
| G16 | Exit status passes through | container adapter; **`docker run`'s own 125-127 collide** (below) | stays |
| G20 | The fence takes its checkout from its own location | port: stays; the validator passes the checkout under test explicitly and the container binds it at the same path | stays |

**What stops being used on GHA** (once Amendment CF is accepted and its stage lands): the bwrap
layer of the validator's fence and of the setup's containment (duties 7, 10, 12, 14 and the GHA
half of 4). What is removed outright: the bwrap install and the AppArmor sysctl in
`validate-setup`, and with them F1's nesting residual. `scripts/hermetic.sh` can go once no
recipe or doc calls it. No bwrap code leaves `scripts/isolation.py`, because the factory keeps
it (below).

**What stays:** the port (duties 1-3, 5, 6, 9, 11, 15, 16, G16, G20) plus the new container
adapter, and **the bwrap adapter as the factory's local fence**. The factory still runs fenced
keys after parts A and B: the stateful probe, the fallbacks and the `union`, `postland`,
`molecule` and plain `finish` columns (section 2). A container adapter there would need duty
13's label sweep of dead owners' containers, which this ADR does not accept. Retiring the
factory's fence waits until the factory runs no fenced key or the operator accepts that sweep.

**Net, the home-grown fence grows; it is not reduced.** C2 adds to `scripts/isolation.py` a
`ContainerRunner`, the inspect read-back of the hardened flags, a writable-proof refusal rebuilt
for container mounts, the exit-status mapping, the `$HOME` owner and mode, and the front door's
outer-fence pass-through, and it removes no adapter: bwrap and `none` stay. The operator's
2026-12-22 direction was not to patch or extend this fence. The seed's own direction C names "a
container per key" as a replacement for the GHA fence, but that is still home-grown code in the
same module, so whether C2's extension is acceptable is put to the operator as its own decision
(Operator decisions, item 3). Declining it leaves the GHA validator on bwrap with F1 as written;
C1 and parts A and B do not depend on it, and C2 does nothing for the factory's tmpfs leak.

**The factory's tmpfs leak in the meantime.** Part A lowers how often the factory runs a fenced key
(three light keys at the routed columns, `demos` at `release-exact`); part B does not change it at
all (above, section 1). A fenced `integration` fallback still runs host Dolt servers inside the
fence's scratch, and any fenced run SIGKILLed leaves its scratch. The fence's scratch root is the
caller's `TMPDIR` (`create_scratch`), so pointing the local gate engine's `TMPDIR` at disk moves the
leak off RAM without touching fence code. It is a host environment choice, not a fence change, and
it is the **only near-term lever** on the leak: A waits on headroom, B does not touch it, C2 is GHA
only. It is listed as an operator decision. Leaked scratch is still cleaned by hand, per
`bh-6kgf7j`, but on disk it no longer costs RAM.

### 5. macOS and hosts without Docker

- **Fence.** macOS has no bwrap; the front door's `none` adapter runs unfenced with the loud G19
  warning, as today. Nothing here changes that. The container adapter is not proposed for
  developer machines.
- **Fixtures.** Both images publish `linux/arm64` and `linux/amd64`, so Docker Desktop or colima
  on Apple silicon can run them; testcontainers finds either through `DOCKER_HOST` or the default
  socket. Without one, the container backend skips with a reason (verified on the factory only;
  GHA's no-Docker step ran a pre-fix prototype and proves nothing). macOS itself was not run.
  Whether a macOS developer without Docker may opt into today's host servers instead of the skip
  is left to the molecule; the default must not fall back silently.
- **Gates (not measured).** No spike ran a gate on macOS. By the routing config, which is the
  hive's, a macOS host's gated keys would route to GHA as the factory's do unless routing is off
  on that host, and its local fallbacks would run unfenced under `none`, as today.

## Proposed Amendment CF to trust ADR section 7

This is `bh-m9a3wo`'s draft with the review findings folded in. **It is not applied.** When the
operator accepts it, the text from the heading below goes under section 7 of
`docs/design/remote-verdict-trust-adr.md` as a `####` heading beside Amendment F1, with an
`Accepted:` line added.

### Amendment CF (proposed 2026-12-22): the container fence mechanism

**Date:** 2026-12-22 · **Status: Proposed.** Acceptance is the operator's; an `Accepted:` line
goes here when the operator accepts it. · **Bead:** `bh-1ln07x` (drafted on `bh-m9a3wo`) ·
**Amends:** section 7's **fifth bullet** ("The fence will change"), whose example spelling
`container:<runtime>` is replaced; and these parts of Amendment F1:

- "Who writes it: the validator" — the sentence "It selects `bwrap` explicitly and never falls
  back to an unfenced run" (the validator now selects the container adapter explicitly) and the
  sentence that the candidate's `scripts/isolate` "still fences its legs, nested inside the
  validator's fence" (legs now pass through);
- "No candidate code on the bare runner of a fenced key before the proof" — "the same fence with
  the host network kept for the downloads" (the containment becomes the same container on a
  bridge network);
- the residual "Nesting on a hosted runner" (retired: no nested bwrap starts);

and, by its last bullet, section 4's validator path set. F1's "Where" bullet (the proof outside
every writable mount) is restated for the container, not changed. **F1 is itself Proposed**, so
CF is accepted with F1 or after it, never alone.

**Why.** Section 7 anticipated a container adapter and named its mechanism `container:<runtime>`.
`bh-m9a3wo` showed that a container on a GitHub-hosted runner holds the four checks and every F1
containment fact probed, so the bwrap layer and its scratch handling can leave GHA. It also
showed that the anticipated spelling can never count: the port, the verdict reader and the shard
schema refuse a colon, while the trust config accepts it. And it showed what a container does not
hold (G13) and what it breaks if nothing changes (nested bwrap, and a `hermetic: DISABLED` line
that forces `unfenced`).

**Decision (proposed).**

- **The mechanism is named `container-<runtime>`** (`container-docker`, `container-podman`),
  never `container:<runtime>`. `fence.mechanism` follows the shared name rule
  (`^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$`). The trust config validator refuses a
  `fence_mechanisms` entry that breaks that rule, a colon name included, so no allow-list can name
  a mechanism no verdict can carry.
- **"Fenced" keeps its meaning.** The validator's copy of the port runs the same four checks,
  with the same probe script, in a container created from the same run arguments as the key's
  command, only the command differing, and records the proof outside every mount before the
  command starts, as F1 requires of the bwrap fence. A run that cannot create the container exits
  125 and the key does not run; there is no fallback to bwrap or to no fence.
- **The container contract**, pinned by the contract kit (`tests/harness/isolation_probe.py`)
  rather than by the proof: no network but loopback (`--network none`, or the namespace of a
  validator-started sidecar that is itself `--network none`); a read-only root; every capability
  dropped; no new privileges; the runner's uid (rootful) or the caller's mapped uid (rootless);
  no container-runtime socket and no host path under `/run` mounted; writable mounts limited to
  the checkout, the report directory, the uv cache and an anonymous scratch volume; the checkout's
  `.git`, `.beads` and common dir read-only; **`$HOME` a fresh tmpfs owned by the command's uid,
  mode `0700`** (a world-writable `1777` `$HOME`, the prototype's Podman workaround, does not meet
  the contract); the image pinned by digest, the digest a constant of the adapter.
- **"Fenced" depends on the hardened flags, which the four checks do not observe.** A container
  started without `--cap-drop ALL`, `no-new-privileges`, the read-only root or with a socket
  mounted would still print four passes. So the validator reads the created container's recorded
  configuration back from the runtime (`inspect`) before starting it, refuses with exit 125 a
  container whose configuration differs from the contract, and records the image digest, the
  runtime's version and the inspected flags in the proof beside the four checks. The contract kit
  tests each flag's absence as a refusal.
- **The writable-proof-path refusal is rebuilt for the container.** The port's refusal today
  parses bwrap's `--bind` argv. The container adapter refuses to start when the proof path lies
  under the host source of any writable mount (`-v`, `--mount type=bind`) or inside the runtime's
  volume storage, because a proof the command could rewrite after the checks proves nothing.
- **Exit statuses: `docker run`'s 125-127 collide with the port's.** `docker run` exits 125 when
  the runtime fails, 126 when the command cannot be invoked and 127 when it is not found, and
  passes any other status through; the port's `FRONT_DOOR_EXIT` is also 125. So the adapter never
  takes `docker run`'s status as the command's: it creates the container, maps a create or start
  failure to the front door's 125 with an `isolate:` line, and reads the command's own status from
  the runtime (`wait` or `inspect`) and passes it through (G16). The contract kit pins a command
  exiting 125, 126 and 127 passing through unchanged and a runtime failure exiting 125. Under
  Amendment RR, 125 is a decided exit code, so a fence that could not start would read as a
  decided red of a key without JUnit; for the keys `bh-1ln07x` routes it is masked, since a JUnit key
  with no failing test case is never decided (RR item 8) and `demos` never reaches a column RR
  applies to (RR.4), but a future non-JUnit key at `submit` would need the 125 told apart.
- **The runtime socket is the validator's.** On a fenced key's runner no candidate code runs
  where it can reach the socket. The setup's download containment is the same container on a
  bridge network, never the host network.
- **Nesting.** Inside a container fence the candidate's own front door does not start bubblewrap;
  it passes its legs through without printing a `running UNFENCED` or `hermetic: DISABLED` line.
  This grants the candidate nothing: an inner front door can make a key read as unfenced, never as
  fenced, because the proof is the validator's.
- **Lifetime is not one of the four checks.** A container outlives a SIGKILLed client. On a hosted
  runner the job's end bounds it. A long-lived host that runs this adapter is out of scope of this
  amendment; it needs its own decision (see the residuals).
- **Fixtures.** A fenced key cannot start containers. Servers its tests need run inside the
  fence, as host processes the tests start on loopback (as today: `bh-m9a3wo`'s e7 ran
  `hq-storage`'s Dolt tests that way inside the container), or as validator-started sidecars whose
  network namespace the key's container joins.
- **Staging.** Every mechanism an allow-listed validator digest is expected to record on the
  hosted runner is in `fence_mechanisms` while that digest is allow-listed. (Not every mechanism
  it *can* record: today's `fence_mechanism_of` can return `setuid`, `userns`, `sysctl` or
  `apparmor` by host, and on the runner, whose setup switches the AppArmor restriction off, it
  records `sysctl`, the one name the live list carries.) So `container-docker` is added in the
  same operator change that allow-lists the first validator digest expected to produce it, never
  later (otherwise every fenced verdict reads advisory and its key falls back to a fenced local
  run), and after a GH1 rerun of that digest shows the attest job carrying it. `sysctl` stays
  listed until no allow-listed digest is expected to record it. One run's shards come from one
  validator digest; shards of one key that disagree are `mixed`, as today.
- **The front door's pass-through lands before the switch.** The validator is main's and the
  front door is the candidate's, so a candidate without the pass-through fails inside the
  container (nested bwrap exits 1) and its key falls back to a fenced local run. The pass-through
  lands on main first and is harmless under the bwrap validator; every in-flight tree that will
  be validated carries it (epic containers refreshed from main); and the GH1 rerun that clears the
  switch runs on a candidate that has it.
- **The validator path set (section 4) gains the container adapter module.** The digest changes
  and is recorded per `docs/runbooks/validator-digest-allow-list.md`; allow-listing it is the
  operator's step.

**Residuals (stated, not closed by CF).**

- **Escapes through the kernel, runc, crun or the daemon** are outside the four checks, exactly
  as bwrap bugs are. The runner user can reach the daemon socket (it is in group `docker`, and has
  passwordless `sudo` anyway); only validator code runs there.
- **The environment allow-list passes the whole `BH_` prefix.** A `BH_*` credential not named
  in the `gate` profile's `unset_env` reaches the command, in a container as under bwrap
  (`bh-m9a3wo` Evidence 5). CF changes how names are passed (`-e NAME`), not which.
- **Artifact squatting is unchanged.** CF changes the runtime of the fenced jobs, not the job
  graph, the bound verdict ids (`bh-m0ze1f`) or the bound collect documents (`bh-f0r49c`). The
  residuals F1 lists for `not-applicable` keys stand as written. They were not re-examined.
- **The setup's `uv sync` containment in a container is unmeasured.** No spike ran it. The
  bridge network should also close F1's abstract-socket residual for the containment (the host's
  abstract unix sockets live in the host network namespace); that is inferred, not measured.
- **Sweep or Ryuk.** On a long-lived host, nothing bounds a container whose client was
  SIGKILLed. Ryuk covers testcontainers' own containers only, and missed one in 12 kill runs. A
  run-start sweep of labelled containers whose owner is dead is not decided here.

**What CF does not decide.** It does not change the signing or verifier trust boundary, the
acceptance table, `fence_exempt_keys`, accept mode or the remote-red policy. It does not make a
container fence on the factory or a developer machine. It does not decide arm64 runners, `--init`
on GHA, or what the runner does with a running user container when a job is cancelled.

## Consequences

- **Part A is a config change only.** It takes three fenced keys (`packages`, `bd-cli`,
  `hq-storage`; 0.5-1.2 GB each locally) off the factory at `check`, `submit`, `merge` and
  `finish-exact`, and `demos` at `release-exact`, at the cost of about 2-3 more minutes per routed
  `check`, and only once large-job headroom keeps heavy keys from falling local.
- **Part B removes host `dolt sql-server` processes and their trees from unfenced runs** at about
  today's wall time and 4-13 % less peak memory. It adds testcontainers as a test-group
  dependency and Docker, a root-equivalent socket, as a test prerequisite for those tests. It
  does not remove the `bd serve` orphan, it does not change fenced runs, and it does nothing for
  the `bh-hermetic-*` leak.
- **Part C1 is cheap insurance.** Even if the container fence never ships, refusing colon names in
  the config validator stops an allow-list entry that can never count. The section 7 spelling
  itself changes only with CF.
- **Part C2 changes the trust argument's fence**, so it waits on the operator accepting CF (with
  or after F1), on the operator accepting a net extension of the fence, on the front-door
  pass-through reaching main and every in-flight tree, a new validator digest and a GH1 rerun.
  Until then the GHA validator stays on bwrap and F1 stands as written.
- **The factory keeps a fence, and the module grows.** `scripts/isolation.py` stops using bwrap on
  GHA but keeps it for the factory and gains the container adapter. The tmpfs leak is lowered in
  frequency by A only, and moved off RAM only by a disk `TMPDIR` (operator decision 7), until the
  factory runs no fenced key.

**`bh-6kgf7j`'s acceptance table, row by row.** Its rows are quoted from the bead.

| `bh-6kgf7j` case | Its outcome | After this ADR's parts |
|---|---|---|
| A normal submit/merge/finish on the factory | no gated key runs locally under the fence (all routed to GHA); fallback-to-local stays possible and is reported | **In part**, once A ships: met at the routed columns for the three light keys and `demos`. Not met for the stateful probe, the fallbacks, and the `union`, `postland`, `molecule` and plain `finish` columns (section 2). Fallbacks stay possible and print a gate line; capacity skips show in `bh doctor` |
| A stateful test that needs a dolt server | runs it in a testcontainers container; no `bh-hermetic-*` or pytest dolt trees left in /tmp after the run | **Premise wrong**: the stateful key has no Dolt-backed tests; every `server_store` consumer is in the `integration` key (`bh-b7lqh1` Evidence 1). For those tests, unfenced: no Dolt tree and no `bh-hermetic-*` left, but 32 MB of pytest `basetemp` until its retention is set. In the gate the `integration` key runs fenced (on GHA, or a factory fallback), where testcontainers cannot run, so it keeps host servers in the fence's scratch |
| A test run killed with SIGKILL | its containers are reaped; nothing is left in /tmp | **Not met.** Containers reaped in 11 of 12 kill runs; 2.1-6.7 MB left in `TMPDIR` (factory); a `bd serve` + proxy pair survives (section 1) |
| Spike numbers | wall time and peak memory measured, before and after, for the stateful key's dolt fixtures, and recorded on the decision bead | **Met, for the integration key's fixtures** (the stateful key has none): both baselines and the per-worker shape, wall and peak, on the factory and GHA, in section 1's table and `bh-b7lqh1`. Recorded in this ADR, the decision bead's committed record; the bead's own fields carry no copy (a short note on `bh-1ln07x` would satisfy a literal reading). The factory's 82-test JSONs were not retained |
| GHA trust | the trust ADR is amended for whatever replaces the runner-side fence, before the fence code is removed | **Written, not in force.** CF is proposed for the operator, F1 under it is still Proposed, and the sketch keeps the bwrap validator until CF is accepted. No fence code is removed by any part |
| Fence code | `scripts/isolation.py` removed, or reduced to an optional adapter that the ADR still requires | **Not met.** Nothing is removed; C2 adds a container adapter. bwrap stays as the factory's local fence, which this ADR's section 4 requires, not the trust ADR. Whether to extend the fence at all is operator decision 3 |

## The implementation molecule (sketch only, not filed)

Filed by `/bh:replan` on epic `bh-ozhgz0` only after the operator answers this ADR; it then
supersedes `bh-6kgf7j`. Listed here as a sketch. Three tracks are independent of each other and
can run in parallel: C1 (step 1), A (steps 2-3) and B (steps 4-5). C2 (steps 6-9) runs in the
order given, and only after the operator accepts CF (with or after F1) and the fence extension.

1. **Validator refusal** (C1): `ValidationTrustConfig` refusing a `fence_mechanisms` name that
   breaks the name rule, with a test. Independent; can go first. The section 7 example spelling
   changes with CF (step 7), not here.
2. **Large-job headroom** in the router: `bh-2dtg2c` and its prerequisites in epic `bh-cl7bri`
   (filed there, not by this molecule). The precondition for A.
3. **Operator step, not a bead:** publish the routing change; then measure the routed gate's
   overhead at `check` and `submit`, a `demos` acceptance at `release-exact`, and capacity skips.
4. **Container store backend** (B, in parallel with 2-3): `server_store` and `hive.py`
   server-mode routing, the explicit fence/Docker selection, `BEADS_DOLT_AUTO_START=0`,
   `get_archive` template copy, no `bd dolt start`, loopback ports including Ryuk's, `basetemp`
   retention, testcontainers in the test group, the six unrun consumers; then the conformance
   `BdHive` path as its own item.
5. **`bd serve` containment**: the `BH_TEST_BD` parent-death wrapper and the upstream proxy ask,
   or `bd serve` in the container; until then the API-route tests' SIGKILL gap is recorded.
6. **Front-door outer-fence pass-through, on main first.** Harmless under today's bwrap
   validator, because it lands while that validator is live. Then every in-flight epic container
   is refreshed from main, and so is every open bead branch forked from one (resumed or
   refreshed), so every tree the switched validator will see carries it. A tree
   without it fails inside the container and its fenced keys fall back to a fenced local run.
7. **Container adapter** (C2), with CF written into the trust ADR with its `Accepted:` line:
   `ContainerRunner` with the contract kit, G13 declared not
   provided, the four negative controls, the inspect read-back, the rebuilt writable-proof
   refusal, the exit-status mapping, `$HOME` owner and mode.
8. **Validator switch**: `validate_runner.py fence` and the setup containment on the container
   adapter, bwrap and the AppArmor sysctl dropped from `validate-setup`, a new digest, and a GH1
   rerun over every fenced key and its shards **on a candidate that has step 6's pass-through**.
9. **Operator step, not a bead:** allow-list the new digest and `container-docker` in one change
   (CF's staging bullet). Until then the switched validator's verdicts are refused
   (`validator-digest-unknown`) and its keys fall back local, as after any validator digest
   change (`docs/runbooks/validator-digest-allow-list.md`). While it lasts, every fenced key
   falls back to a local run on the factory, including `stateful` and `integration` (11 GB and
   12.5 GB peak), so keep the window short: allow-list soon after the GH1 rerun.
10. **Later, separately decided:** validator-started Dolt sidecars for the `integration` key; the
    factory's local fence (bwrap kept, or a container adapter with a sweep); retiring
    `scripts/hermetic.sh`.

## Operator decisions

Decided 2026-12-22 by the operator (partial GO). Each entry keeps the recommendation and records
the answer.

1. **Accept the partial GO and its staging order, or amend it.** Recommended: accept.
   **Decided: accepted.**
2. **Accept, amend or reject Amendment CF**, with or after F1, which is itself still Proposed.
   Recommended: decide together with item 3, since CF is only needed for C2.
   **Decided: deferred to CF** (CF stays Proposed).
3. **Whether C2's net extension of `scripts/isolation.py` is acceptable** under the 2026-12-22
   direction not to extend the fence. It adds a container adapter and removes no adapter. It does
   nothing for the factory's tmpfs leak; its gains are on GHA (no nested bwrap, no AppArmor sysctl,
   the daemon's `inspect` as a second witness). Recommended: accept, because the seed's own
   direction C names "a container per key" as the GHA replacement, counting it as an extension,
   not a reduction. Declining costs little: the GHA validator stays on bwrap, F1 stands, and C1,
   A and B proceed unchanged.
   **Decided: deferred to CF.**
4. **Publish the routing change after headroom (recommended) or now.** Publishing now risks heavy
   keys falling to the factory (section 2). Either way it costs about 2-3 more minutes per
   `bh work check` on a change that touches these keys, because routing config cannot keep
   `check` local while `submit` routes. The alternatives are a `check-subset-<key>` recipe per key
   (a repository change; it runs locally and, as these keys fence, under the local fence) or
   dropping the keys from the `check` profile (no `check` signal for them). Recommended: accept
   the slower `check`; it is the price of taking the keys off the factory's fence.
   **Decided: per-key `check-subset-<key>` recipe** (the repository-level exception) rather than
   the slower `check`.
5. **Whether to set `on_remote_red_keys: fail` for the four routed keys (Amendment RR).**
   Recommended: not now. RR is Proposed, not accepted; these keys are light locally (0.5-1.2 GB,
   32-193 s p50), so a fenced local rerun costs little against `stateful`'s; and under `fail` a
   host-coupled false red refuses a green tree until the operator republishes config. Revisit
   once RR is accepted and fenced fallbacks of these keys show up in the run manifests.
   **Decided: not now.**
6. **Whether to add a labelled-container sweep as Ryuk's backstop, or accept a rare leftover.**
   Recommended: accept the leftover, no sweep. The one miss in 12 left a container on the Docker
   root, which is disk on both hosts, not tmpfs, and a sweep is the cleanup `bh-6kgf7j` moves away
   from. Revisit if `docker ps -a` with the harness label shows leftovers in practice.
   **Decided: no sweep.**
7. **Whether the factory's local gate engine moves its `TMPDIR` to disk** as the interim for the
   tmpfs leak. Recommended: yes. It is the only near-term lever: B does nothing for the
   `bh-hermetic-*` leak, A only lowers its frequency and waits on headroom, and C2 is GHA only.
   Leaked scratch still needs hand cleaning, but on disk it costs no RAM. The speed cost of disk
   scratch for fenced runs was not measured.
   **Decided: yes, disk `TMPDIR`**, as an operator config step (not a bead).

## What was not measured

- The routed gate's real overhead (dispatch lookup plus poll gap) at `check` and `submit`; a
  `demos` acceptance at `release-exact`; how often a key falls local by capacity in practice.
- The factory numbers of the 82-test fixture sample were read from output that was not retained
  (the JSONs were removed with scratch); later runs are committed. Six of the 16 `server_store`
  consumers and the conformance `BdHive` path were not run. The hive path and the no-Docker skip
  were not run on GHA. macOS was not run at all: neither its fixtures nor how its gates route.
- What the 2.1-6.7 MB left in `TMPDIR` after a SIGKILL of a container run consists of, and
  whether setting `basetemp` retention removes it; so `bh-6kgf7j`'s "nothing is left in /tmp" is
  not shown to be reachable by B's listed work.
- Ryuk's one miss: no Ryuk log or usable `docker events` capture exists for it.
- A key run through `validate_runner.py run` and `validate-dispatch.yml` with the container
  adapter: only a hand-built `just attest-hq-storage`, n = 1 per configuration. The sharded heavy
  keys and their nested legs, peak memory under the container fence, and an attest job carrying
  `container-docker` to an accepted verdict (nothing was signed).
- The setup's `uv sync` containment in a container; `--init` on GHA; arm64 runners; whether the
  runner removes a running user container on job cancel; `$HOME` ownership and mode under rootless
  Podman with a `0700` tmpfs.
- Escapes through the kernel, runc, crun or the daemon, and the artifact-squatting residuals
  (not re-examined).
- Amendment RR's `fail` policy for the four keys, and any wall-time comparison of local and remote
  runs on the same tree (the local numbers are from the factory's own gates, a different tree).
- The speed cost of a disk `TMPDIR` for fenced runs on the factory (operator decision 7).

## Recommendation

**Partial GO**, staged:

1. **Now:** C1, the config validator refusing colon names (the section 7 spelling waits for CF).
   And, as the only near-term relief for the factory's tmpfs leak, the operator's disk `TMPDIR`
   for the local gate engine (decision 7).
2. **Next:** large-job headroom (`bh-2dtg2c`, epic `bh-cl7bri`), then the operator publishes the
   four-key routing change (`docs` stays local) and the overheads are measured.
3. **In parallel with 2:** B, the per-worker container store backend for unfenced runs, including
   `hive.py`'s server-mode routing, with the `bd serve` / `bd db-proxy-child` SIGKILL gap carried
   as a named open item until its containment lands. B does nothing for the `bh-hermetic-*` leak.
4. **After the operator accepts Amendment CF (with or after F1) and the fence extension:** C2, in
   this order: the front-door pass-through on main, every in-flight epic container refreshed from
   main, then the container adapter and the validator switch, then a GH1 rerun on a candidate
   that has the pass-through, then the digest and `container-docker` allow-listed together.
   Skipping the first two sends in-flight trees' fenced keys back to fenced local runs.
5. **Not now (NO-GO):** retiring the bwrap adapter on the factory. It stays as the local fence for
   the stateful probe, fallbacks and the `union` / `postland` / `molecule` columns until the
   factory runs no fenced key or a container sweep is accepted. Routing `docs` (A') is also a
   NO-GO.
