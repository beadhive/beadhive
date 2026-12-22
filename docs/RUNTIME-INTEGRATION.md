# Runtime integration guide — Gas City as a `work.runtime`

How a process host such as Gas City (GC) plugs into BeadHive's dispatcher loop, how it proves it
does so correctly, and what to do when it cannot. Decisions and rationale live in the
[Gas City runtime seam ADR](design/gas-city-runtime-seam-adr.md); this guide is the how-to.
Reference detail for each piece is in [WORK.md](WORK.md#the-runtime-seam).

## The Gas City runtime: `beadhive-gascity`

The Gas City runtime lives in **this repository**, as the optional package
[`packages/beadhive-gascity`](../packages/beadhive-gascity/README.md) (bh-1kvun). Core `bh` does
not depend on it or on Gas City. It declares the `beadhive.runtimes` entry point `gascity` and a
`beadhive.plugin_settings` check for `plugins.gascity`, and it launches every seat through the
[seat manager](#the-seat-manager-run-a-loop-scheduled-seat-on-your-host). It is not published:
that is a release decision.

- **Supported:** Gas City 1.5.1 with its **tmux** session provider, bd 1.3.4, Dolt 2.3.5, tmux
  3.8 (what ran in the sandbox, with stand-in seats; bd 1.3.0 also ran there, but bh's bd floor
  is 1.3.4 since the release-channels ADR, OD5, so 1.3.0 to 1.3.3 are refused). With the `latest`
  channel's bd 1.4.0 (schema v74) a city needs **Gas City 1.5.2**: gc 1.5.1 cannot open a v74
  store, and gc 1.5.2 works with bd 1.3.0 up to, but not including, 1.5.0 and never migrates by
  itself. Every other
  session provider is unsupported, and the runtime's pre-claim check refuses them.
- **What ran:** `bh work loop` turns in which bh claimed the bead, a gc tmux session hosted the
  seat manager and the stand-in seat, the result was recorded on the bead and the loop harvested
  it; a cancellation turn at the wall-time cap; a restarted loop adopting a live session; and the
  strict conformance kit with `--loop` (`GO`). A turn whose seat manager never starts (a broken
  provider command) ends after `plugins.gascity.start_timeout` with its reason on the bead's
  cause, decided through a start gate so a late session cannot start the seat (bh-u7ywc3). A
  turn whose manager died after the gate and before its lock, where the runtime cannot prove
  that process gone (a host that is not Linux, a different host or pid namespace, a reused pid),
  stays in flight on purpose, with the wall-time cap on or off; the package README gives the
  manual recovery. The package README has the evidence and what was not verified. It is a
  functional loop, not a validated integration.
- **gc writes to bead stores by itself.** Gas City 1.5.1 runs `bd recompute-blocked` on `gc
  start` and `gc rig add` for each Dolt-backed bd scope it treats as its own (see
  [bh-kf8d3](spikes/bh-kf8d3-gas-city-remote-url-token.md) and bh-1kvun's notes). The runtime runs
  neither command and never points gc at the hive's store. Do not add a hive's repository to a
  city as a rig, and snapshot a store before letting gc near it: whether gc treats a hive on bh's
  shared Dolt server as its own was not tested.

## Gas City: keep credentials out of Dolt remote URLs

This applies to any Gas City city that uses a Dolt remote, with or without BeadHive.

**Do not put a token or password in a Dolt remote URL** (no `user:token@` before the host). When a
pull has to merge, Dolt writes the whole URL into the commit message
(`Merge branch 'main' of <url> into main`), and the next push gives that commit to everyone who can
read the remote. Changing the URL later does not remove it.

**This includes the git `origin` of a repository you add as a rig.** On a gc-managed or
`--beads-transport direct` city, `gc rig add` copied the token from the git `origin` URL into a
Dolt remote and **committed it to your code repository** in `.beads/config.yaml`, so an ordinary
`git push` of that commit publishes it. Remove the token from `origin` before `gc rig add`.

Measured with gc 1.5.1, Dolt 2.3.5 and a fake token on a local git-over-HTTP remote
([report](spikes/bh-kf8d3-gas-city-remote-url-token.md)). In `.beads/metadata.json`, `dolt_mode`
is `proxied-server` on a default city and `server` on a gc-managed or direct one.

- In a gc-managed city, a merging `gc dolt pull` or `bd dolt pull` (bd 1.3.0 and 1.3.4) wrote the
  token into a commit message. `bd dolt push` published it, and so did `gc dolt sync` with
  `GC_DOLT_REMOTE_<DB>` naming the remote. Switching to `bd dolt pull` is therefore not a fix. The
  beads changelog says bd 1.4.0-rc.2 and later fix bd's own server-mode pulls but not
  `gc dolt pull`; neither claim about 1.4 was tested.
- We found no gc 1.5.1 operation that runs `gc dolt pull` by itself. A person or your own script
  runs it, and the `gc dolt sync` script suggests it when the city is behind. **Publishing can be
  automatic:** with `GC_DOLT_REMOTE_<DB>` set for the supervisor, the 15-minute
  `dolt-remotes-patrol` order pushed a waiting merge commit with no further command.
- `gc dolt pull` and `gc dolt sync` also print the full URL, even when `gc dolt pull` refuses a
  remote that is not `file://`. bd and Dolt store it in plain text on disk.
- A fresh default (proxied) city did not expose these routes: `gc dolt pull` and `sync` did
  nothing, bd 1.3.4 refused to add, pull or push a remote, and `gc rig add` derived none. Other
  city topologies behave differently, so still keep the token out.

### Use a git credential helper

For a git remote over HTTP, leave the credential out of the URL and let git supply it:

```sh
bd dolt remote add origin git+https://git.example.com/acme/city-beads.git
```

Dolt runs `git` for these remotes. Configure a
[git credential helper](https://git-scm.com/docs/gitcredentials) for the user (and `HOME`) that
runs gc, its Dolt server and bd. It must answer without prompting, or the transfer fails with
`terminal prompts disabled`.

Verified over `git+http://` against a local server that required a password, with git's `store`
helper and with a custom shell (`!`) helper: `bd dolt push`, `bd dolt pull`, `gc dolt pull` and
`gc dolt sync` worked, the pushed merge commits named the URL without the token, and with no helper
the push was refused. `store` keeps the token in plain text in `~/.git-credentials`.

Not tested: TLS (`git+https://`), keychain or secret-manager helpers, SSH keys, DoltHub, Dolt's
own remote API and cloud-storage remotes. This section makes no claim about them.

### If a URL already held a token

1. **Revoke or rotate the token.** Treat it as known to everyone who can read the remote. The
   steps below do not undo that.
2. Find commits that name a URL with an `@`, in the city and in each rig:
   `bd sql "SELECT commit_hash, message FROM dolt_log WHERE message LIKE '%://%@%'"`.
   It searches only the current branch of that database. A match shows the token on screen.
3. Set up the helper, then run `bd dolt remote remove origin` and
   `bd dolt remote add origin <url without credentials>`. The next merge commit was clean, but old
   commits stayed. With bd 1.3.4 the old URL also stayed on disk, in a commented-out line of
   `.beads/config.yaml` and in
   `.beads/dolt/<db>/.dolt/git-remote-cache/*/repo.git/config`. Check logs too.
4. For a rig, also fix its git `origin`, then list code commits that put a URL with an `@` into the
   bd config: `git log --all --oneline -G'://[^/"]*@' -- .beads/config.yaml`.

## Choosing a mode

There are two supported integration modes, and the conformance kit makes the choice (ADR
Decision 6).

```text
GC runtime passes beadhive.runtime.conformance?
  ├─ yes → Mode 1: declare a beadhive.runtimes entry point "gascity"; hive sets work.runtime: gascity
  └─ no  → which kit check failed?
        ├─ GC-fixable (argv mapping, outcome sink, idempotence) → fix and re-run
        └─ structural (lifecycle writes, session_id lost on restart) → Mode 2
```

| | Mode 1: BH loop, GC process host | Mode 2: delegated molecule, GC formula controller |
|---|---|---|
| Who picks and claims work | BH loop | GC, for members labelled `dispatch-owner:gc` |
| Who hosts the process | GC runtime behind `schedule()` / `observe()` | GC session running one `bh role` item wrapper |
| Outcome path | outcome sink in bead metadata | wrapper stdout `SeatRun` |
| Gates, bounce, merge | BH | BH (a bounce returns the member to BH) |
| Hive loop mode | `work.dispatch.loop: bh` | `work.dispatch.loop: gc` |

Mode 1 is the default target. Mode 2 is the fallback when the kit reports a structural failure.
BH's side of the stand-down is built: `work.dispatch.loop: bh | gc` and the `dispatch-owner:gc`
member label are read by one predicate (see
[`work.dispatch.loop`](CONFIGURATION.md#workdispatchloop--who-owns-the-dispatcher-loop)). The rest
of the Mode 2 BH-side work, the `bh plugin gc` integration, is not filed. It is planned on demand
if a GC runtime lands on the Mode 2 side of the tree, so a Mode 1 success leaves nothing
speculative behind.

## Mode 1: plug a runtime into the loop

`bh work loop` drives every seat through the hive's `work.runtime`: it resolves the runtime once
at start, calls `schedule()` for each dispatch, `observe()` for each in-flight seat and
`on_gate_resolved()` for each gate it sees resolve. A runtime that cannot drive the loop fails the
loop start with a `runtime_unavailable` line and never falls back to another runtime. That covers
an unregistered name, `temporal` (not implemented), `claude` (the Task-tool fanout, which has
nothing for the loop to schedule) and a factory that returns something that is not a `Runtime`.
`--seat-binary` and `--baml-required` configure the `local` runtime's launch, so a plugin runtime
refuses them (`runtime_conflict`) rather than dropping them.

### From `pip install` to a first loop pass

1. **Install the package** that provides the runtime, into the environment of the `bh` that is on
   `PATH`: the loop claims each bead through a `bh work next` subprocess found on `PATH`, so a
   plugin installed anywhere else is invisible to it. For example
   `uv tool install --force --with gc-runtime beadhive` (best-effort uv fallback: the native routes
   install no plugin packages, so a plugin package needs the Python environment; or
   `pip install gc-runtime` into that same environment), where `gc-runtime` stands for your package.
2. **Declare the entry point** in that package's `pyproject.toml`. The entry-point *name* is the
   `work.runtime` value it provides:

   ```toml
   [project.entry-points."beadhive.runtimes"]
   gascity = "gc_runtime.runtime:register"
   ```

   The object is either a `register()` callable that takes no required arguments and calls
   `register_runtime("gascity", factory)` itself, or a `(cfg, entry)` factory that bh registers
   under the entry-point name:

   ```python
   from beadhive.runtime import register_runtime

   def make_gascity(cfg, entry):          # the loaded config and hive entry, either may be None
       return GasCityRuntime(cfg, entry)  # your Runtime implementation

   def register():
       register_runtime("gascity", make_gascity)
   ```

   A package may also call `register_runtime` at import, but then something must import it
   first. The entry point is what makes the runtime selectable by name.
3. **Select it per hive** (or for the host):

   Add a `work:` block to the hive's **existing** `managed_repos` entry; do not add a new entry,
   because an entry without its `provider`/`org`/`repo` triplet is malformed:

   ```yaml
   managed_repos:
     - provider: github      # your existing entry's triplet, unchanged
       org: acme
       repo: tool
       prefix: tl
       work:               # <- the only addition
         runtime: gascity  # this hive only; `work.runtime` at the top level sets the host default
   ```

   `bh config set work.runtime gascity` is the host-level form. What your runtime needs besides
   its name goes in its [plugin settings](#plugin-settings).
4. **Check it resolves.** Run `bh hive ready` from inside the hive checkout (it takes no hive
   argument). It reports `work.runtime` as missing, naming the runtime
   and the entry-point group, when it does not.
5. **Run the conformance kit** statically, then with the loop probe (see below). Both need
   nothing from BeadHive's own fixtures.
6. **Run a first loop pass:** `bh work loop <epic>`. The first pass reclaims, adopts any live
   sessions an earlier loop left (adoptable runtimes only), then dispatches.

### How `bh` finds the runtime

`register_runtime(name, factory, replace=False)` raises on a second registration of a name unless
`replace=True`. Nothing is imported eagerly: when a name is not registered, `get_runtime` imports
**only** the `beadhive.runtimes` entry point whose name equals `work.runtime`, and no other entry
point in the group. A failure names the runtime and the group and is one of: not installed,
import error, name mismatch (the `register()` ran but did not register that name), or not
callable. The built-ins `local`, `claude` and `temporal` are registered by `bh` itself. `local`
is deliberately not an entry point, so the default runtime never depends on installed package
metadata.

**Syntax at load, strict at use.** Config load checks only that `work.runtime` is a well-formed
name (letters, digits, `_`, `.`, `-`, starting alphanumeric). It does **not** consult the
registry, so a hive that selects `gascity` still loads on a host that lacks the package. The
registry check, which loads the entry point, runs where the value is used: `bh work loop`,
`bh config set`, `bh config validate`, `bh hive ready` and `bh doctor`. An unregistered name
fails closed there, with the list of registered names.

> **The published schema still lists only built-ins.** The published config schema (contract v1
> line) enumerates only `claude`, `local` and `temporal` for `work.runtime`, and its description
> of the key is stale (it says the registry is checked when the config loads). A plugin name such
> as `gascity` is accepted by `bh` itself, but an external validator of the published schema
> rejects it until the next contract major. That follow-up is tracked as `bh-esnpc`. It is a
> next-major item, not a blocker for Mode 1.

### Plugin settings

A runtime reads its own settings from `plugins.<plugin_id>`, host-wide and per hive, with one
call. Use it with the `(cfg, entry)` your factory is given:

```python
from beadhive.runtime import plugin_settings, register_runtime

def make_gascity(cfg, entry):
    settings = plugin_settings(cfg, entry, "gascity")   # {} when nothing is configured
    return GasCityRuntime(
        city_path=settings.get("city_path"),
        baml_required=settings.get("baml_required", False),
    )
```

`plugin_settings(cfg, entry, plugin_id)` returns a fresh plain dict: the top-level
`plugins.<plugin_id>` block with the hive entry's own `plugins.<plugin_id>` merged over it
(mappings key by key, lists and scalars replace, **the per-hive value wins**). `cfg` and `entry`
may each be `None`. It reads only what you pass it, so pass the loaded config and the hive entry
rather than reading config files yourself, and never another plugin's block. A `plugin_id` that
is built in, or is not lowercase letters, digits and `-`, is a `ValueError`. When your package
[declares a check](#declaring-how-settings-are-checked), the merged settings must pass it, else
the call raises `beadhive.runtime.PluginSettingsError`, a `ValueError` naming the refused keys
and never their values; raised from your factory, it fails the loop start with
`runtime_unavailable`. When nothing is configured the call returns `{}` without running the
check, so your code must still handle a missing required setting.

The id is yours to choose and need not equal the runtime name, though using the same name is
clearest. Settings never select or enable your runtime: that is `work.runtime`. They are not for
secrets: keep a reference (an environment variable name, a file path) and resolve it yourself.
Where the blocks live, who may set them and what to do before a fleet uses per-hive blocks are in
[CONFIGURATION.md](CONFIGURATION.md#third-party-plugin-settings).

The [seat manager](#the-seat-manager-run-a-loop-scheduled-seat-on-your-host) runs in its own
process and does not read your block. Pass what it needs as arguments to `manager.command()`.
`manager.hive_dir(entry)` is the hive directory for the `entry` your factory is given: pass it as
the `hive_dir` of `manager.observe()` and `manager.check_launch()`.
`manager.manager_running(session_id, state_dir=...)` says whether a manager holds the session's
lock on this host, so a runtime can tell a live seat from a host session it lost track of.

#### Declaring how settings are checked

Declare a [JSON Schema](https://json-schema.org/) (Draft 2020-12) in a `beadhive.plugin_settings`
entry point **named after the plugin id**. The object is the schema mapping, or a callable with
no arguments that returns it:

```toml
[project.entry-points."beadhive.plugin_settings"]
gascity = "gc_runtime.settings:Settings.model_json_schema"   # or "gc_runtime.settings:SCHEMA"
```

```python
from pydantic import BaseModel, ConfigDict, Field

class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid")   # refuse a typo'd key by name
    city_path: str | None = Field(None, pattern="^/")
    baml_required: bool = False
```

Beadhive imports only the entry point named after a plugin that a config block names, and only
when it judges or reads those settings, never at config load
([the table](CONFIGURATION.md#third-party-plugin-settings) lists where). Naming `plugins.<id>` in
a config is enough: any installed package's entry point of that name is imported, **whatever
`plugin_kernel.allow_external_entry_points` says**. Your check is third-party code running inside
`bh`, so keep its module cheap to import and free of side effects: it is imported by
`bh config set`, `bh config validate` and a fleet config publication.

The check is a schema and not a function over the values, on purpose: Beadhive writes every
message from the failing key and your schema's constraint, so a refused value cannot be echoed.
What that means for the schema:

- Only the schema runs. A pydantic validator in your model does not. Check what a schema cannot
  express (a path that must exist) in your runtime, and do not put the value in the error.
- Your constraints (`type`, `enum`, `const`, `pattern`, bounds) are printed to the operator, so
  never build them from a secret or from the operator's own values.
- Declare setting names under `properties`. An undeclared key below the first level prints as
  `<item>`.
- `default` values are not applied to what `plugin_settings` returns, and `format` is not
  enforced. `$ref` must point inside the schema (`#/...`).
- Keep `required` for keys every block must hold. It applies to the top-level block alone as well
  as to each overriding hive's merged settings. A key that differs per machine can be `required`:
  a fleet publication does not refuse its absence, and each host's validation does.
- An `anyOf`/`oneOf` is reported against the one branch whose type fits the value, so an optional
  nested model names the failing key inside it. When several branches fit, the key holding the
  `anyOf` is named.

### The `Runtime` protocol

A `name` attribute and three operations, plus optional capabilities
([WORK.md](WORK.md#the-runtime-seam)):

- `schedule(bead_id, role, *, workspace, instructions, session_id, model=None, decision=None)
  -> RoleHandle` starts the `bh-<role>` seat for the bead. GC maps these arguments to its own
  session shape.
- `observe(handle) -> RoleOutcome` reports what is known now: `running`, `done`, `blocked`,
  `handoff` or `failed`. It is a status read, never a wait, and never authoritative about bead
  lifecycle: bead state wins.
- `on_gate_resolved(resolution: GateResolution)` is called for each review gate the loop sees
  resolve, with `GateResolution(gate_id, bead_id, verdict, feedback_ref)`. `verdict` is `approved`
  or `changes_requested`, and `feedback_ref` is set only for a bounce. Delivery is at-least-once,
  so the hook must be idempotent. It can wind a session down, or keep one warm and attach the
  feedback. It must not re-dispatch: the loop's `resume-changes-requested` decision calls
  `schedule()` again.

Optional capabilities are detected per runtime, so a runtime that implements only the three
operations is valid and passes the kit:

- `cancel(handle) -> RoleOutcome | None` stops a run (the wall-time cap, a lease-loss shutdown).
  Without it the loop degrades instead of failing. A non-adoptable runtime gets the cause written
  and its claim released, with the session left to the runtime. An adoptable runtime's bead stays
  in flight and its claim is left to the lease, with one warning, so the bead is never started
  twice.
- `notify(handle, message) -> bool` delivers a one-line message to a live run.
- `close()` releases the runtime's own resources. The loop calls it on **every** shutdown, so an
  adoptable runtime's `close()` must not stop its sessions.
- `adoptable = True` opts in to restart adoption, below.
- `check_launch(role) -> str | None` refuses a launch that would certainly fail, before any claim.
  `bh work loop` calls it for every role before its first pass and exits 1 on a refusal, and the
  loop calls it again before each claim and each spawn, halting with no bead written. Return the
  one-line reason (name the program and the config key), or `None` when the launch should work
  or you cannot know. A runtime that starts sessions on another host, or with an environment the
  loop cannot see, leaves it out. `LocalRuntime` offers it: it checks the first word of
  `work.dispatch.seat_command` against the child's `PATH`. It never runs the program, and the
  refusal names only the program and the key, never the template, whose arguments may hold a
  credential. A `LocalRuntime` subclass that replaces `schedule()` is not checked unless it
  overrides `check_launch` too. Not covered: a program removed between the pre-claim check and
  the spawn still fails at spawn, with the bead claimed and no cause recorded.

If `observe()` or `cancel()` raises, the loop logs it and retries, rather than crashing the pass.
The limit, `LocalLoop(runtime_error_limit=...)`, defaults to 3 and counts consecutive raising
*calls* for a bead, not passes. The third raising `observe()` answers `failed`. After the limit
on `cancel`, an adoptable runtime's cap is treated as unenforceable and is not retried.

### Restart adoption (adoptable runtimes)

A runtime whose sessions outlive the loop sets `adoptable = True`. The loop (never the runtime)
then writes a `bh.runtime.handle` document on the bead after each `schedule()` and removes it
when the turn is harvested. A restarted loop reclaims, then adopts: it calls `observe()` once for
each `in_progress` bead it owns whose handle names the runtime, and a `running` answer puts the
bead back in flight with no second `schedule()`. Details are in
[WORK.md](WORK.md#persisted-runtime-handles-and-restart-adoption--bhruntimehandle). What a
runtime author needs to know:

- **A plain stop leaves the sessions running.** Do not end them in `close()`.
- **Adoption runs after reclaim**, so a bead `bd reclaim` has already reverted is dispatched
  again under a fresh session id, and the old session's late outcome record never answers for it.
- **Lease expiry wins, and it means the claim's `lease_expires_at` timestamp.** `bd reclaim`
  reverts a claim only after a grace window past expiry (its `--older-than` flag, a fixed
  10 minutes by default), so expiry and "reverted" are not the same moment.
- **An expired lease is never adopted, even inside that grace window.** A restarted loop checks
  `lease_expires_at` before it calls `observe()`. A session whose claim has expired is not
  observed, adopted, heartbeated or harvested, and its claim is not released. The loop logs
  `session_not_adopted_lease_expired` and leaves the bead to `bd reclaim`. Once reclaimed, the
  bead is dispatched again under a fresh session id. Expect that session to be left running in
  your runtime, and expect its late outcome record to be ignored.
- **Accepted gaps.** A session whose handle write failed (or whose loop crashed between
  `schedule()` and the write) is not adopted and can run alongside a re-dispatch. A loop that
  stops for good leaves its sessions to lease expiry. An adopted run's cause reason reads
  `exit None`, because an outcome-sink record carries no exit code.
- **No operator reclaim verb yet.** Nothing stops a manual reclaim of a bead with a live session.
  `bh-zaxga` adds `work.reclaim` with `--force`; until then, lease expiry is the protection.

### Foreground `bh role` always runs locally

Everything the loop dispatches goes through `runtime.schedule` and `runtime.observe`. The one
accepted exception is the foreground `bh role` (one seat in the operator's terminal, with live
forwarding, signals and the outcome writer), which spawns its child directly. It runs locally even
when `work.runtime` names a plugin runtime. A guard test pins the spawn callers: `LocalRuntime`,
the foreground `bh role`, and the [seat manager](#the-seat-manager-run-a-loop-scheduled-seat-on-your-host).

### Ownership: process liveness only

A registered runtime owns spawning, restarting and reaping its own sessions, and nothing else. It
must not claim, assign or change the status of a bead, write a label, write a metadata key except
through the outcome sink, or resolve a gate. A session GC restarts is valid only if it answers
`observe()` for the **same** `session_id`. With `work.dispatch.loop: bh`, you must turn off GC's own
orphan sweep and gate sweep, and keep its formula dispatch off, for hive beads.

### The outcome sink

A GC session is not a child process of BH, and GC's subprocess provider discards stdout, so the
seat's `SeatRun` cannot be read off a pipe. The outcome sink writes it to the bead instead. Launch
the seat like this:

```sh
bh role developer --bead <id> --outcome-sink bead --session-id <session_id>
```

The reader is `beadhive.outcome.observe(handle)`: the classified record when present, `running`
when absent. The record schema, classification and stale-session rules are in
[WORK.md](WORK.md#outcome-sink-in-bead-metadata--bh-role---outcome-sink-bead). Things GC must
know:

- **The flag is on the `bh role` wrapper, not on the `bh-<seat>` binary.** The seat binaries do
  not gain `--outcome-sink`, so GC must launch seats through `bh role`, never the seat binary
  directly.
- **Session ids are write-once.** The record lives at `bh.outcome.<session_id>` and an existing
  key is never overwritten. A retry or restart of a turn needs a **fresh session id**, otherwise
  the first record (possibly a synthesized failed one) stays final. This is the one exception to
  the same-`session_id` rule above: it applies to a restarted *live* session answering
  `observe()`, not to re-running a finished turn.
- **`--outcome-sink bead` implies a foreground headless run.** It refuses `-d` and the hitch
  backend. The writer stamps the seat worktree's identity, and falls back to `$BH_DEV`, the git
  user, then `$USER` when no profile is stamped.
- **Wire release 2.36.0** added the optional `outcome_sink` and `session_id` parameters to the
  role wire operation. A GC client driving `bh role` over the wire needs a bh at or past that
  release.
- **`bh role` does not fit a seat the loop scheduled.** It claims the bead itself and writes its
  own instructions. For a Mode 1 runtime, launch the seat manager below instead.

### The seat manager: run a loop-scheduled seat on your host

The seat manager is the one supported command for a runtime whose sessions are not the loop's
child processes. The loop has already claimed the bead and called `schedule()`. The runtime
starts the manager as its session program with `schedule()`'s own inputs, and reads the result
back in `observe()`:

```python
from beadhive.runtime import RoleHandle, manager

class GasCityRuntime:
    name = "gascity"

    def schedule(self, bead_id, role, *, workspace, instructions, session_id,
                 model=None, decision=None):
        argv = manager.command(bead_id, role, workspace=workspace, instructions=instructions,
                               session_id=session_id, model=model, decision=decision)
        start_gc_session(argv, key=session_id)   # your host's session start
        return RoleHandle(bead_id=bead_id, session_id=session_id)

    def observe(self, handle):
        return manager.observe(handle, hive_dir=self.hive_dir)

    def on_gate_resolved(self, resolution):
        pass
```

`manager.command()` returns `<python> -m beadhive.runtime.manager --bead … --role …
--workspace … --instructions … --session-id … [--model …] [--decision <json>]`. Every other
flag is optional and defaults the way `LocalRuntime` does: `--seat-command`, `--bundle` and
`--harness` from `work.dispatch.*` and `harness` for the workspace's hive; `--hive-dir` (where the
outcome record is written) from the hive entry, else the workspace; `--actor` from the
workspace's stamped identity; `--state-dir` `$BH_HOME/seat-manager`. A routing decision crosses
the process boundary as `manager.decision_document(decision)`, and carries its own harness. A
bare `model` is translated for `--harness`, else for the configured harness: when the loop was
started with `bh work loop --harness X`, pass `harness="X"` too, or the manager translates the
model for the configured harness instead.

**What it does.** It launches the seat exactly as `LocalRuntime.schedule` does for the same
inputs: the same launch checks, routing block, harness model translation, workspace validation,
argv, `BAML_PROFILE_DIR`, run journal records and process group. A parity test pins this. It
holds the seat's pipes, so the cancel steps that write to the seat's stdin are available, and it
records the result through the outcome sink.

**What it does not do.** It never claims, assigns or changes the status of a bead, writes a label
or a cause, or resolves a gate. Its one bead write is `bh.outcome.<session_id>`. A refused launch
is recorded as the turn's result (`blocked` for a strict routing block, `failed` otherwise), not
written as a cause, because causes are the loop's.

**Launch checks.** Pass `baml_required=True` (`--baml-required`) to get the per-role qualified
launch checks of `bh work loop --baml-required`. The loop still refuses `--baml-required` for a
plugin runtime (`runtime_conflict`), because the protocol has no way to pass it on, so the runtime
decides this itself, for example from its own [plugin settings](#plugin-settings).

**One seat per loop session.** Everything is keyed on the **loop's** session id, never on the
host's session id or alias. The manager holds an exclusive lock for that id while it runs. A
manager that finds the lock held, a result already recorded, or a seat already started by a
manager that died, starts no seat: the last case records a crash instead. So a host that
relaunches an exited session under the same id, or starts a second session with the same alias,
never runs the seat twice.

**Closing the host session.** Gas City relaunches a session whose program exited, so close the
session once `observe()` returns a terminal answer (each relaunch only finds the result and
exits). Start the manager with `hold_after_result` (`--hold-after-result <seconds>`) so the
program is still running when you close it: then the close is an ordinary hard stop. Without it,
`gc session close` of a session whose program had already exited failed in the sandbox with
`unexpected pane process state` (rc 1), although `gc session list` showed the session gone
afterwards. The hold ends at once on SIGHUP or SIGTERM; it is off by default. A second manager
started for a session another one holds (a relaunch or a duplicate session with the same alias)
holds too, so closing that session is an ordinary stop as well.

**Recording.** The result goes first to a write-once local record (`<state dir>/<session>.record.json`,
written with `fsync`), then to the bead. If the bead write is cut off (the host killed the manager,
or the store was down), the local record stays. The next manager start for the session, or
`manager.observe()` with a `hive_dir`, publishes it. `observe()` publishes only while it holds the
session lock, that is once no manager is running, because the outcome sink assumes one writer per
session; while a manager runs, it answers from the local record and leaves the write to the
manager. So the manager itself retries a bead write that failed, once, after any hold or linger
and before it releases the lock (on a hard stop that retry has the rest of the host's deadline:
on tmux, about 4 s from the first signal less the stop). If the retry fails too, the result stays
in the local record only. Any later `observe()` of the session with a `hive_dir` publishes it,
and so does any later manager started for the session; a loop that has already settled the turn
does not observe it again, so a runtime that wants the bead record should call `observe()` once
more after the host session is gone. `observe()` answers from the local record when this host has
one, else from the bead. It answers `failed` for a session whose manager started the seat and
died without recording, and writes the crash record so the answer is stable. It answers `failed`
from local state only once it holds the session lock, that is once it knows no manager is
running; if it cannot find that out (the lock file cannot be opened, for example `EMFILE`), it
raises, so the loop's runtime-error budget applies and a live seat is never settled as failed.
Give the manager and the runtime the same `BH_HOME`: a runtime on another host sees only the bead
record. The session files are owner-only (0600). The bead write is always made as a named actor
(`--actor`, else the workspace's resolved identity), never bd's own default, which inside a Gas
City session is the session's `BEADS_ACTOR`.

If the local record cannot be written (a full disk, an unwritable state directory), the manager
still writes the bead and exits with status 3. A manager whose own setup fails after its
arguments are read (a `--decision` that is not JSON, config that will not load) records a refused
launch, but only while it holds the session lock and only when the session has no record and no
`.started` marker, so it never writes a result for a session another manager owns or already
ran. It publishes to the same hive directory and as the same actor a normal run would, as far
as they still resolve.

**Output.** The manager reads nothing from stdin and writes nothing to stdout or stderr, so
typed text, a closed stdin and a hung-up terminal (`EIO`) do not affect it. It keeps the
descriptors it was started with open, unused: on tmux, closing the last descriptor on a pane's
terminal makes tmux treat the pane as dead and hang it up (measured: SIGHUP 0.2 s later). Its log is
`<state dir>/<session>.log`: one JSON line per event, with a monotonic `t`. Exit status 0 means
a result is recorded for the session (or another manager owns it); it does not mean the seat
succeeded. Status 3 means no local record could be written (the bead write was still tried); 2 is
an argument error, with nothing recorded.

#### Checking the seat program before the claim

The manager starts the seat program from `work.dispatch.seat_command` (`bh-{role}` by default),
and the beadhive package installs none. When your managers start on the loop's host with an
environment you know, offer `check_launch` so a missing program refuses before the claim:

```python
    def check_launch(self, role):
        return manager.check_launch(role, hive_dir=self.hive_dir, env=self.session_env)
```

Pass the same `seat_command` you pass to `manager.command()`, if any. The check reads the
program's place on that `PATH` and never runs it. A program path relative to the bead worktree is
not judged, because the worktree is not known before the claim. If the seat still fails to
start, the manager records a refusal that names the program and the config key.

#### Stopping a managed seat

SIGINT, SIGHUP and SIGTERM are handled from before the seat is spawned. The first one starts one
stop, and later ones can only make it harder. The cancel steps run in order, each only when it
fits the signal received:

| Step | First signal SIGINT | First signal SIGHUP or SIGTERM |
|---|---|---|
| cooperative (wrap-up line, up to 60 s) | skipped | skipped |
| hard (control request on stdin), wait `--soft-grace` (1.0 s) | sent; a later SIGHUP or SIGTERM cuts the wait short | skipped |
| signal: SIGTERM to the seat's direct child, hold the pipe `--envelope-grace` (0.6 s) for its envelope | if it is still running | if it is still running |
| reaper: group SIGTERM, then group SIGKILL, `--terminate-grace` (0.25 s) each, polled until the group is empty | always | always |

- **The cooperative step is always skipped.** The [stop spike](spikes/bh-4vcb2-gc-session-stop.md)
  found no stop path that leaves time for it.
- **A hard stop is the normal case.** Gas City pool sessions, `gc stop --force`, `gc session
  close`, `kill`, `suspend`, `reset` and drain send no SIGINT. Only `gc stop`, `gc restart` and
  `gc supervisor stop` of a manual session send SIGINT first, and the window after it has no
  guaranteed length.
- **SIGINT is treated as a stop.** Gas City's `gc session submit --intent interrupt_now` also
  sends SIGINT, so it stops the seat.
- **A seat is never sent SIGINT.** A SIGINT-cancelled run exits 0, which reads as done.
- **The graces fit tmux.** There Gas City sends the seat SIGTERM itself at the manager's first
  stop signal, SIGKILLs the seat 2.0 s later and the manager 4.0 s after its first signal. For a
  seat that ignores SIGTERM, the manager's ladder empties the group within about 2.3 s and then
  writes the local record. The manager's own SIGTERM to the seat is then a second one; whether
  that disturbs a real seat's envelope is not verified.
- **The manager never exits while the seat's process group is alive.** An early exit disables
  Gas City's own cleanup.
- **After a stop that only saw SIGINT, the manager waits for the hard stop.** The seat is reaped
  and the result recorded, but the manager stays up for `--soft-linger` (6 s) or until SIGHUP or
  SIGTERM. In the sandbox, a manager that exited inside the interrupt window made gc's following
  stop fail ("unexpected pane process state"). With the wait, gc's stop succeeded and its SIGHUP
  ended the wait 4.5 s after the SIGINT. gc's window is its `shutdown_timeout` (default 5 s):
  raise `--soft-linger` with it.
- **The result of a stop** is the seat's own envelope when it printed one, else a killed-run
  envelope naming the signal and the rung. The local record also keeps the signals received, the
  steps taken and the signals sent. `observe()` reports the rung in `RoleOutcome.cancel_rung`.

#### What a Gas City run showed

Measured on 2026-11-28 in the bwrap sandbox (Gas City 1.5.1, tmux provider, bd 1.3.0, a manual
session per run, stand-in seats, no model). The build column says which code each row ran: "this"
is the submitted code byte for byte; "round 1" is the build reviewed as 2fc58ecd, whose paths for
those rows (a first bead write that lands, no second manager) the later changes do not alter; the
kill row ran the build before the first review, whose stop path is the same. Each run recorded
exactly one result, locally and on the bead, and left no seat, watchdog or manager process behind:

| Run | Build | Signals the manager got | Steps | Local record after the first signal | Bead record after the first signal |
|---|---|---|---|---|---|
| seat finishes (`done`), `--hold-after-result 600`, then `gc session close` | this | SIGHUP and SIGTERM, from the close | none (the seat had finished) | 6 ms after the seat exited | 1.19 s after the seat exited |
| seat finishes (`done`), no hold | round 1 | none | none | 6 ms after the seat exited | 0.92 s after the seat exited |
| `gc session close` | round 1 | SIGHUP | hard skipped; SIGTERM to the child (gc had sent one too) | 0.04 s | 1.07 s |
| `gc session kill`, seat ignores SIGTERM | before the first review | SIGHUP | SIGTERM to the child, group SIGTERM, group SIGKILL | 1.5 s | 2.4 s |
| `gc stop` of a running manual session | round 1 | SIGINT, then SIGHUP and SIGTERM | control request, then SIGTERM after 1.0 s | 1.10 s | 2.11 s |

- **Closing a finished session.** With the hold, `gc session close` succeeded (rc 0) and its
  SIGHUP ended the hold. Without it, gc relaunched the exited session about 57 s later, the new
  manager found the result and exited, and the following `gc session close` failed with
  `unexpected pane process state` (rc 1), with the session gone from `gc session list` all the
  same. This reproduced on the round 1 build.
- **gc relaunches, and nothing runs twice.** After `close`, gc started a replacement session
  about 3.5 s later (the spike's unexplained replacement). Every later manager found the result
  and started no seat.
- **The SIGINT stop.** gc logged its following stop as a success; its SIGHUP ended the manager's
  wait 4.8 s after the SIGINT.
- **gc's start call takes about 17 s.** A stop or a seat exit before it ends is logged by gc as a
  failed start (`session died during startup`, or the stop is canceled into a hard stop with no
  SIGINT). The manager records the result the same way.
- **The late-publish path was not needed in any run.** The bead write took 0.9 to 1.4 s and
  always finished before gc's 4 s SIGKILL. It is covered by tests, not by a Gas City run.

#### Limits

- **A SIGKILLed manager records nothing itself.** The manager starts `beadhive.process_watchdog`
  for the seat's group in its own session. When the manager dies, the watchdog SIGTERMs the
  group, then SIGKILLs it 2 s later. The next `observe()` or manager start records a crash. Not
  covered: a whole-cgroup kill, OOM or reboot that also kills the watchdog, and the moment
  between the seat's spawn and the watchdog's start. On tmux, a stop also kills the seat
  directly.
- **Some failures leave no record at all.** A manager killed before it takes the session lock, an
  argument error (exit 2: without a session id and bead there is nowhere to record), and a state
  directory that cannot be created all leave `observe()` answering `running`. A runtime's
  `observe()` must also check that the host session is alive, and fail the turn when it is not.
- **One session on two hosts is not covered.** The lock, the `.started` marker and the local
  record keep one seat per session only among managers that share a `BH_HOME` on one host. Two
  managers for the same session on two hosts can both start a seat, and only the first bead
  write lands: the outcome key is write-once, so a manager on one host that only failed its setup
  can take the key before the other host's real result. Start a session's manager on one host.
- **Host launch form.** Start the manager so it is the host's tracked process. On Gas City's
  tmux provider, use the provider `command` (gc runs it as `env -u … <command>`, so the program
  is the pane process). A `start_command = "exec …"` fails there, because `env` cannot run the
  shell's `exec`. On `subprocess`, the default `sh -c` wrapper leaks the session on stop. The
  [`beadhive-gascity`](../packages/beadhive-gascity/README.md) runtime supports tmux only.
- **Not tested with a real model seat.** The graces are starting values from stand-in seats.

### Host requirements

- **A third-party `close()` must not stop sessions of an adoptable runtime.** See the restart
  adoption notes above.
- **Minimum `bd` version: 1.3.4**, and **1.4.0 for a store migrated to schema v74**.
  `bd update --claim` is an atomic, actor-idempotent compare-and-set from 1.3.0, and BH treats a
  non-zero `--claim` exit as a clean "lost the race", so a second driver such as GC may claim
  from the same store. The floor is 1.3.4, the release qualified with the pinned Dolt
  (release-channels ADR, OD5). An older `bd` is refused by name. bd 1.4.0 migrates the store to
  schema v74, which a 1.3.x bd cannot open, so on a v74 store BH also refuses a 1.3.x `bd` by
  name (before bd's own schema-skew error); on a v66 store a 1.3.x `bd` keeps working. The
  refusal follows the store, not the channel: both toolchains ship the same `bh`.
  A version that is not a plain tagged release (a dev, HEAD or rc build such as
  `bd version 1.1.0 (dev)`) cannot be judged and is allowed.
- **HQ outside `BH_HOME`.** A runtime that keeps HQ elsewhere sets `hq.path` (or `BH_HQ`, which
  wins). See [CONFIGURATION.md](CONFIGURATION.md) for what follows it.

## Run the conformance kit

Passing the kit is the GO condition for documenting a GC runtime as supported. The Gas City
runtime lives in this repository ([`beadhive-gascity`](../packages/beadhive-gascity/README.md),
whose factory for the kit is `beadhive_gascity.conformance:make_runtime`); the kit ships in
`beadhive.runtime.conformance` and needs no BeadHive fixture. Run it in two steps. The
**static run** calls the runtime directly. From the command line, with a factory
`package.module:callable` that takes a `RuntimeEnv` (not the `(cfg, entry)` registry factory) and
returns a `Runtime`:

```sh
python -m beadhive.runtime.conformance gc_runtime.conformance:make_runtime
```

Then repeat it with the **loop probe**, which drives one turn through BeadHive's real dispatcher
loop. A Mode 1 GO should be earned with both:

```sh
python -m beadhive.runtime.conformance gc_runtime.conformance:make_runtime --loop
```

The same probe is `run_conformance(factory, loop=True)` from Python, or `loop_probe = True` on a
`RuntimeConformanceSuite` subclass under pytest (implement `make_runtime(self, env)`). Exit status
is 0 only when every check passed. `--timeout` bounds each check (default 60 seconds). See
[WORK.md](WORK.md#the-conformance-kit--beadhiveruntimeconformance).
`env.seat_command` is a `work.dispatch.seat_command` template for a stand-in seat that the runtime
must launch with the settled `bh-<role>` argv. Some checks pass the factory an env whose command
ends with `--conformance-turn <turn>`, so launch the command of the env you are given.

### Your runtime records the result

Like a real seat, the stand-in only prints its `SeatRun` on stdout. It records nothing, so your
runtime must get the result to `observe()` itself: hold the pipe and classify stdout (what
`LocalRuntime` does), or capture it and store it through the outcome sink once the seat ends,
including when it crashes and printed nothing. GC's subprocess provider discards stdout, so in
production GC launches seats through `bh role --outcome-sink bead` ([above](#the-outcome-sink)),
and that wrapper records. The kit's scratch workspace is not a registered hive, so `bh role`
cannot run in it: GC's kit adapter must capture the stand-in's stdout itself and call
`env.hive.record_outcome(bead_id, session_id, stdout)`. A GO therefore proves the adapter's
launch and `observe()` mapping, not the `bh role` wrapper.

Beyond the clean turns, the kit checks that the verdict is the one the seat printed (a `blocked`
seat that exits 0 is `blocked`, and a silent exit 0 is not `done`) and that a seat which crashes
without printing, by non-zero exit or by signal, ends terminal and not `done`. A runtime that
reports `done` or stays `running` there fails. See
[WORK.md](WORK.md#who-records-the-result).

### Reading the verdict

The runner prints a PASS or FAIL line per check, then one verdict (an invalid run prints one
`INVALID hive_seat_contract` line instead of the check lines):

| Verdict | Meaning | Next step |
|---|---|---|
| `INVALID RUN` | The `DisposableHive` broke its seat contract (`hive-side`), so the run **proves nothing about the runtime**. No check ran. It outranks every other verdict. | Fix the hive's `seat_command()` and re-run. Choose no mode from this run. |
| `GO` | Every check passed. | Mode 1: register the runtime and set `work.runtime`. |
| `NOT YET` | One or more checks failed, and every failure is GC-fixable. | Fix the runtime and re-run. |
| `INCONCLUSIVE` | At least one failure is **BH-side** (`bh-loop`: BeadHive's own loop mishandled a turn the runtime ran correctly) and none is structural. GC-fixable failures may be present too. | The BH-side failure is not the runtime's to fix: report it to BeadHive and re-run. Fix any GC-fixable failures as for `NOT YET`. |
| `NO-GO` | At least one structural check failed (`same-session-id` or `no-lifecycle-writes`). | **This routes GC to Mode 2.** |

Each failure names the ADR invariant it broke and its fix class: GC-fixable, structural or
BH-side. A structural failure wins over a BH-side one, so a run with both reads `NO-GO`. The nine
checks and the loop probe's invariants, with their classes, are tabulated in
[WORK.md](WORK.md#the-conformance-kit--beadhiveruntimeconformance). The
outcome sink round trip is not one of them: it exercises BH's own writer and reader, never the
runtime, so it is tested in BH's suite and does not affect the verdict. A crash inside
the runtime or its factory is reported as a GC-fixable failure, so it reads as `NOT YET`, never
`NO-GO`.

### Which hive the verdict came from

By default, when `bd` is on `PATH`, the kit runs against a `BdHive`: a real scratch beads store
whose snapshots read status, assignee, labels, metadata and gates from `bd` itself. That is what
lets `no-lifecycle-writes` catch a runtime that runs `bd update --claim`, `bd label add` or
`bd gate resolve`.

**The loop probe needs `bd` on `PATH`.** It seeds a scratch bd store and, while it runs, points
`BH_HOME` and `BH_CONFIG` at a throwaway config that reads beads over the `cli` route and unsets
the shared-server environment variables, then restores them all afterwards. On a `FileHive` it
fails as `bh-loop`, and the pytest suite skips it.

Without `bd`, the static kit falls back to a JSON `FileHive`, and a clean run prints `GO (FileHive:
bd-level lifecycle writes NOT exercised)`. **A GO on FileHive does not exercise bd-level
lifecycle writes**: a runtime's `bd` writes never reach the hive's JSON files, so the check that separates
Mode 1 from Mode 2 cannot fail there. Do not treat that verdict as the Mode 1 GO. Re-run where
`bd` is available. To run over your own store, implement the `DisposableHive` protocol; its seat
must print only, record nothing and honor `--conformance-turn`
([WORK.md](WORK.md#the-conformance-kit--beadhiveruntimeconformance)).

## Mode 2: the fallback

On a `NO-GO`, GC works the hive's molecule as a formula controller instead (ADR Decision 6):

- BH hands a whole molecule's ready members to GC. A `dispatch-owner:gc` label on a member makes
  BH stand down: the picker, `bh work next` and the loop's reclaim skip that member. Lifecycle
  verbs (`bh work claim`, `submit`, `review`, `merge`, gate resolution) still work on it.
- GC runs exactly one BH command per member, a `bh role` item wrapper, as a one-shot session. The
  wrapper holds the pipes and emits `SeatRun` on stdout, so no outcome sink is needed.
- GC works the hive's beads directly in the shared store, or `tracks` them from its own city. The
  hive declares `work.dispatch.loop: gc` so BH stands down from the concerns GC's loop owns.
- Ownership returns to BH at `submit`. Review, merge and gates stay BH's, and a bounce ends
  delegation for that member.

## Further reading

- [Gas City runtime seam ADR](design/gas-city-runtime-seam-adr.md): decisions, the Mode 2
  contract, the loop-ownership table.
- [Runtime tiers ADR](design/work-runtime-tiers-adr.md): the invariants every tier preserves.
- [Three-way comparison](design/gas-frameworks-comparison.md): where Gas City and BeadHive
  overlap.
- [bh-kp64s.1 spike](spikes/bh-kp64s.1-gc-runtime-adapter.md): the Mode 1 NO-GO this seam
  resolves.
