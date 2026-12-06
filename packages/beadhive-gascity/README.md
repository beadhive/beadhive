# beadhive-gascity

An optional runtime for `bh work loop`: `work.runtime: gascity` makes a
[Gas City](https://github.com/gastownhall/gascity) city host each seat the loop schedules, one gc
session per turn, on gc's **tmux** session provider. The loop still claims, harvests, records
causes, resolves gates and merges; gc only hosts the process.

This is a **first, functional loop**, not a validated integration. It was built and run in an
offline sandbox with a stand-in seat (no model). Read [What was tested](#what-was-tested) and
[Not verified](#not-verified) before you use it. Core `bh` does not depend on this package or on
Gas City, and nothing in core imports it.

## Before you start: two warnings

**gc writes to bead stores by itself.** Gas City 1.5.1 runs `bd recompute-blocked` on its own, on
`gc start` (and the supervisor) and on `gc rig add`, for every Dolt-backed bd scope it classifies
as its own, and records the bd version it ran under in the scope's bd config. It does not ask.
This runtime never runs `gc start` or `gc rig add`, and it never points gc at your hive's store:
gc only hosts processes. But **do not add your hive's repository to the city as a rig**, and do
not point the city at the hive's Dolt server. Whether gc would treat a hive on bh's shared Dolt
server as its own scope was **not tested**. If you try it anyway, snapshot the store first and test
on a copy.

**Keep credentials out of Dolt remote URLs**, including the git `origin` of anything you add as a
rig: gc and bd can commit the URL, token included, into a pushed commit. See
[the integration guide](../../docs/RUNTIME-INTEGRATION.md#gas-city-keep-credentials-out-of-dolt-remote-urls).

## How it works

1. The loop claims a bead and calls `schedule()`. The runtime writes the seat manager's command
   and environment to an owner-only spool file, `<spool>/<alias>.json`, and runs
   `gc session new <template> --no-attach --alias <alias>` in the city. The alias is `bh-` plus 20
   hex digits derived from the loop's session id.
2. gc starts the template's provider command in a tmux pane:
   `<python> -m beadhive_gascity.session --spool <spool>`. It reads the spool file for
   `$GC_ALIAS`, takes the session's **start gate** (below) and execs
   `python -m beadhive.runtime.manager …`, so the seat manager is the pane process. The manager
   starts the seat (`work.dispatch.seat_command`, `bh-{role}` by default), holds its pipes and
   records the result on the bead (`bh.outcome.<session id>`), exactly as `LocalRuntime` would
   launch it.
3. Each pass, `observe()` reads the result back (`beadhive.runtime.manager.observe`). While
   there is none and a seat manager holds the session's lock, the turn is running, whatever gc
   says. Without a result and a lock holder, the session's start gate (below) decides. If no
   session program has taken it, the runtime asks `gc session list`: a session gc no longer
   lists fails the turn, and a gc that cannot answer leaves the turn running (a gc outage never
   releases a claim while a seat may still run); a turn whose seat manager never starts ends
   after `start_timeout` (300 s by default, with the wall-time cap on or off). If a session
   program took it, gc is not asked at all: the turn ends only once that program's process is
   certainly gone. See [A turn that never starts](#a-turn-that-never-starts).
4. On the first terminal answer the runtime closes the gc session and replaces the spool file
   with a tombstone. gc 1.5.1 sometimes starts a replacement session under the same alias after a
   close; that session finds the tombstone and closes itself, so nothing runs twice. If the close
   fails it is not retried after the harvest; the session then ends when the manager's
   `hold_after_result` expires and gc's relaunch finds the tombstone.
5. `cancel()` (the loop's wall-time cap, a lease loss) closes the session: on tmux that is a hard
   stop, the manager runs its stop ladder and records a killed run, and `cancel()` returns that
   record. It reports a stop only once it is confirmed: by the manager's record, or, when no
   manager ever started, by the runtime winning the start gate (no gc answer is needed, and no
   session gc starts later can run the seat), or, for a session program that took the gate and
   left no manager record, by its process being certainly gone. If the manager may be running
   and gc cannot list or close the
   session, or no record appears within 10 s of the close, `cancel()` raises; the loop keeps the
   turn in flight (its `error` rung) and tries the cancel again on a later pass, which closes
   again if the session is still open. The spool tombstone is written before the close.
6. The runtime is adoptable: sessions outlive the loop, `close()` stops nothing, and a restarted
   loop adopts a live session from its persisted handle.

### A turn that never starts

Sometimes no seat manager ever runs for a turn: the provider command in `city.toml` names the
wrong interpreter or one without this package, `--spool` does not match `spool_dir`, gc cannot
start the pane, or the session program refuses (an insecure spool, an alias that is not ours).
gc may keep listing such a session (the sandbox saw `creating`, `start-pending`, `active` and
`asleep`), so its listing alone cannot end the turn.

Each session therefore has one start gate, `<spool>/<alias>.gate`, created with a hard link so
exactly one side can take it. The session program takes it before it execs the manager. The
runtime takes it before it reports a turn that never started as over. Whoever is second loses:
a session program that loses runs nothing; a runtime that loses keeps the turn in flight and
waits for the manager. So a turn whose manager never started is reported over only when none
runs for it and none can start later, in either order, and also while gc is down.

A session program that runs nothing closes its gc session only when it can show the session is
its own: `$GC_ALIAS` is a `bh-…` alias and tmux names this process as the pane's own
(`pane_pid` of `$TMUX_PANE`). Run by hand, from a seat that inherited the `GC_*` variables, or
from inside another gc session, it closes nothing.

The runtime takes the gate, and fails the turn, when:

- `start_timeout` seconds (default 300, `0` waits for ever) passed since the session was
  requested (or since a restarted loop first saw it) and no manager has started. gc's own start
  took 14-17 s in the sandbox, so the default leaves plenty of room for a slow start;
- nobody took the gate and gc no longer lists the session (the session program refused and
  closed itself, or the pane died);
- the session program could not exec the manager (it marks the gate `exec-failed` with the
  error);
- the loop cancels it (wall-time cap, lease loss) before a manager started;
- `gc session new` failed.

A session program that did take the gate (the gate records its pid, which `exec` keeps as the
manager's, and its host: host name, boot id and pid namespace) ends the turn only when all of
these hold: the gate was taken on this host, that pid no longer exists or is a zombie, no
manager holds the lock, and the manager left no result and no started marker (written before
any seat is spawned). Anything unsure keeps the turn in flight: another or unknown host, a pid
that cannot be checked or belongs to another user, a pid reused by a live process. With a
started marker the manager's own records decide, as before. Some of these turns never end by
themselves; see [A turn that stays in flight on purpose](#a-turn-that-stays-in-flight-on-purpose).

**What a tester sees.** The bead's turn ends (`harvested … incomplete` in the loop's pass
record), the bead gets `dispatch:run_failed`, and its gc session is closed. The reason is in the
cause event, a child of the bead: `bd show <bead>` lists it under CHILDREN as
`State change: dispatch → run_failed`, and `bd show <event-id>` prints the reason, for example:

```text
Reason: exit None; action dispatch; gascity: no seat manager started for gc session
bh-1234… within 300s (plugins.gascity.start_timeout); gc lists it as active. Check the city's
[providers.bh-seat] command (its interpreter, and --spool /home/me/.beadhive/gascity/spool) and
the session's pane output (gc session peek)
```

Other reasons: `gc session … is gone and no seat manager ran for it: the session program
refused or could not run`, `could not start the seat manager <path>: …`, `the seat manager
process for gc session … (pid N) exited before it started a seat` and `cancelled gc session …
before a seat manager started`.

The session program's own words (for example `refusing to run: spool directory … is group- or
world-accessible`) go to the pane's stderr; `gc session peek <alias>` shows the pane while it
is still up. Fix the city before the bead is dispatched again.

### A turn that stays in flight on purpose

One case is never ended by the runtime, **with the wall-time cap on or off**: the session program
took the gate, then the manager died after the gate and before its lock and its started marker
(for example while loading config), and the runtime cannot prove that process is gone. That is
so when the loop runs on a host that is not Linux (no `/proc`), on another host or in another pid
namespace than the pane, or when the pid has been reused by a live process of the same user.

This is deliberate: a turn left in flight costs a stuck bead, a second seat on the same bead costs
far more. (An earlier, unreleased version let the cap end such a turn on gc's listing alone, while
the process might still have been about to start the seat.) The cap does not help: `cancel()` cannot
confirm the stop and raises, and after 3 tries the loop marks the cap unenforceable for that bead.

**What a tester sees.** The bead stays `in_progress` and in the pass records' `in_flight`, its
claim keeps being heartbeated, and nothing is harvested. With the cap on, the loop logs
`runtime_cancel_failed` (`no stop is recorded yet`) and then `wall_time_cap_unenforceable` for the
bead. The session's gate, `<spool>/<alias>.gate`, reads `"state": "started"`.

**Manual recovery.** Run it on the host where gc runs the panes, as the same user and in the same
pid namespace (inside the same container, if there is one): `ps` and `pgrep` see only their own
namespace. It needs `bd`, `jq`, `sha256sum`, `ps`, `pgrep` and `find`. Set `BEAD`, `SPOOL`
(`plugins.gascity.spool_dir`, default `${BH_HOME:-$HOME/.beadhive}/gascity/spool`) and `STATE`
(`plugins.gascity.state_dir`, default `${BH_HOME:-$HOME/.beadhive}/seat-manager`), then paste the
whole block. It is one subshell: every check that does not pass, or cannot be made (a missing
or unreadable input, a tool that does not run), prints `DO NOT RELEASE: <why>` and leaves the
subshell before the release. Only when all pass does it replace the gate and print `RELEASED`.

```sh
( umask 077
  refuse() { echo "DO NOT RELEASE: $*" >&2; exit 1; }
  [ -n "${BEAD:-}" ] || refuse "BEAD is not set"
  [ -d "${SPOOL:-}" ] && [ -r "$SPOOL" ] && [ -x "$SPOOL" ] || refuse "SPOOL is not a readable directory"
  [ -d "${STATE:-}" ] && [ -r "$STATE" ] && [ -x "$STATE" ] || refuse "STATE is not a readable directory"
  # 1. The turn's session id (the bead's runtime handle), its gc alias and its start gate.
  SID=$(bd show "$BEAD" --json | jq -er '(if type=="array" then .[0] else . end).metadata["bh.runtime.handle"].session_id') ||
    refuse "no runtime handle on $BEAD"
  case "$SID" in ""|null|*[!A-Za-z0-9._-]*) refuse "unexpected session id '$SID'" ;; esac
  [ "${#SID}" -le 80 ] || refuse "session id longer than 80 characters"
  ALIAS=bh-$(printf %s "$SID" | sha256sum | cut -c1-20)
  case "$ALIAS" in bh-*[!0-9a-f]*) refuse "cannot compute the alias" ;; esac
  [ "${#ALIAS}" -eq 23 ] || refuse "cannot compute the alias"
  GATE="$SPOOL/$ALIAS.gate"
  [ -f "$GATE" ] && [ ! -L "$GATE" ] && [ -r "$GATE" ] || refuse "no readable gate $GATE"
  [ "$(jq -er .state "$GATE")" = started ] || refuse "gate $GATE does not say \"started\""
  PID=$(jq -er .pid "$GATE") || refuse "gate $GATE has no pid"
  case "$PID" in ""|*[!0-9]*) refuse "unexpected pid '$PID' in the gate" ;; esac
  [ "$PID" -gt 1 ] || refuse "unexpected pid $PID in the gate"
  # 2. No process for the turn: the gate's pid does not exist and no process names the session.
  [ "$(ps -o pid= -p "$$" | tr -d ' ')" = "$$" ] || refuse "ps does not work here"
  [ -z "$(ps -o pid= -p "$PID")" ] || refuse "pid $PID exists: $(ps -o args= -p "$PID")"
  FOUND=$(pgrep -af -- "$SID") && RC=0 || RC=$?
  [ "$RC" -eq 1 ] || refuse "pgrep for $SID exited $RC: $FOUND"
  # 3. No seat was ever started: no started marker and no result for the session.
  FOUND=$(find "$STATE" -maxdepth 1 -name "$SID-*" \( -name '*.started' -o -name '*.record.json' \) -print) ||
    refuse "cannot read $STATE"
  [ -z "$FOUND" ] || refuse "the manager left $FOUND: its records decide, not this procedure"
  # 4. Release: REPLACE the gate (never delete it) with an "ended" one, owner-only.
  printf '{"alias": "%s", "state": "ended", "reason": "ended by hand: no seat manager or seat ran for this turn"}\n' \
    "$ALIAS" > "$GATE.manual" || refuse "cannot write $GATE.manual"
  mv -f "$GATE.manual" "$GATE" || refuse "cannot replace $GATE"
  echo "RELEASED $BEAD (gc session $ALIAS)"
)
```

Why this is safe: no manager process exists for the turn (step 2); a seat is only ever spawned
after the started marker is written, and there is none (step 3); and the gate file exists at
every moment (step 4 renames over it), so no session gc starts later can take it and start a
manager. Deleting the gate instead would let a relaunched pane start the seat. A gate pid that
now belongs to another process (reuse) also refuses: wait until that process has exited, or
leave the turn for the operator. `pgrep` also refuses when any of your own processes has the
session id on its command line (an editor, a `less`, a shell started with it): close it and run
the block again. Every refusal leaves the gate untouched.

The running loop's next pass then harvests the turn as failed (`dispatch:run_failed`, reason
`gascity: ended by hand: …`) and releases the claim; a loop started later that adopts the
bead's handle does the same. If a gc session for the alias is still listed, `gc session close
<alias>` in the city closes it; its program finds the turn settled and runs nothing.

**Known limits.**

- Do not change `state_dir` or `BH_HOME` while turns are in flight: a loop restarted with
  another state directory does not see the manager's records and can read them as absent.
- Starting a nested tmux server inside a seat is not supported.

### What the spool file holds, and for how long

`<spool>/<alias>.json` holds the seat manager's argv and the environment the seat will run with.
That environment is the loop's, filtered: `PATH`, `HOME`, `USER`, `LOGNAME`, `LANG`, `TZ`,
`TMPDIR`, `PYTHONPATH`, `VIRTUAL_ENV`, **every** `BH_*`, `BEADS_*`, `BD_*`, `DOLT_*`, `GIT_*`,
`LC_*` and `XDG_*` variable, and the names you list in `pass_env`. So if the loop's environment
holds values such as `DOLT_REMOTE_PASSWORD`, `BEADS_DOLT_PASSWORD` or `GIT_ASKPASS`, they are
written to the file. Anything else a real seat needs (an API key, `SSH_AUTH_SOCK`) is passed only
when you list it in `pass_env`, and is then written there too.

The file is owner-only (0600 in a 0700 directory) and is replaced by a tombstone (no argv, no
environment) when the runtime settles the turn: a terminal `observe()`, a confirmed `cancel()`,
or a session gc failed to start. It **keeps the environment** while the turn is in flight, and
after that in two cases: a loop that stopped with the turn left for adoption and is never
restarted, and a session you closed by hand (see [Turn it off](#turn-it-off)). Tombstones are
not deleted.

The loop's pre-claim check (and `schedule()`) refuses a spool directory that is not a directory
owned by you with no group or other access, so no bead is claimed for it. The runtime writes through
a fresh `O_EXCL | O_NOFOLLOW` temporary file. The session program refuses to run a spool file that
is a symlink, is not owned by you, or is accessible to group or others, or that sits in such a
directory.

In the pane, the manager and the seat get that environment plus gc's own `GC_*` variables
(including gc's `GC_INSTANCE_TOKEN`) and the terminal variables tmux sets. gc's `BEADS_*`/`BD_*`
values (its `BEADS_ACTOR`, `BEADS_DOLT_AUTO_START=0`, routing off) are dropped.

## Install (from a release)

The package is not on PyPI. Install it into the **same** environment as the `bh` on `PATH`,
because the loop claims beads through a `bh work next` subprocess. It needs `beadhive` 0.42.0
or later (the first release with the core APIs it imports); against an older `beadhive` the
install refuses to resolve.

```sh
# from the release tag's source: core and package from the same commit
uv tool install --force 'beadhive[otel] @ git+https://github.com/beadhive/beadhive.git@<tag>' \
  --with 'beadhive-gascity @ git+https://github.com/beadhive/beadhive.git@<tag>#subdirectory=packages/beadhive-gascity'

# or from a wheel of the package; beadhive itself comes from PyPI, so this works only once
# that release of beadhive is on PyPI
uv tool install --force 'beadhive[otel]' --with ./beadhive_gascity-0.1.0-py3-none-any.whl
```

`--force` replaces the `bh` you installed with `uv tool`.

### Try it beside your installed bh

A separate install directory is not enough: **two `bh` programs on one host share
`~/.beadhive` (`BH_HOME`) and so the same `config.yaml`**. A 0.41.0 `bh` reading a config that
this package's setup changed breaks: a per-hive `plugins` block makes every 0.41.0 command we
tried fail with `host document invalid at managed_repos.<item>: schema_additionalProperties`, and
a top-level `work.runtime: gascity` makes 0.41.0 `bh config validate` fail and switches every hive
on the host to Gas City. To try it without that:

1. Install into two new, empty directories:
   `UV_TOOL_DIR=<new>/tools UV_TOOL_BIN_DIR=<new>/bin uv tool install …` (one of the commands
   above, without touching your installed tool).
2. Run every command of the trial, the loop included, with `<new>/bin` first on `PATH`, and with
   `BH_HOME` set to a third new directory and `GIT_WORKSPACE` to a fourth. Unset `BH_CONFIG`,
   `BH_HQ`, `BH_HUB`, `BH_CACHE` and `BH_WORKTREES` (and their `WS_` forms), and every `BEADS_*`,
   `BD_*` and `DOLT_*` variable: each of them can point the trial back at your real files, store or
   Dolt server. Then `bh config init` creates the trial's own config; `bh config path` shows which
   `config.yaml` is in use.
3. Use a scratch git repository with its own bd store as the hive, as the sandbox runs below did:
   never one of your hives, and never a store on a shared Dolt server. In the scratch repository,
   `bd init` makes an embedded store by default; before you go on, check that `bd dolt status`
   prints `Dolt engine: embedded (in-process, no server)`. Put the repository at
   `$GIT_WORKSPACE/<provider>/<org>/<repo>` and register it in the trial's config with
   `bh hive onboard <provider>/<org>/<repo> --prefix <prefix>`, run with the trial's environment
   (this registration step was not tried here). Do not add `--global` to `--claude` or `--codex`:
   it writes a grant for bh's shared worktrees directory into that harness's global
   configuration (for Claude Code, your global settings), outside the trial. Its worktrees then
   go under the trial's `BH_HOME`, and any git hooks bh installs land in that scratch repository.
4. Set the runtime on that one hive's `managed_repos` entry rather than at the top level.
5. Use a disposable city. A Gas City supervisor runs for the user on the host, not for one city,
   so the trial's city and any other city of yours may share it (inferred, not tested).

Before you use the older `bh` with a config this trial touched (for example if you skipped step 2),
undo it: `bh config unset work.runtime` and `bh config unset plugins.gascity` for top-level
settings, and delete the `work.runtime` and `plugins:` lines from each `managed_repos` entry by
hand; then run the older `bh config validate`. Checked on 2026-11-29 against a scratch
`BH_HOME`: with those lines gone, 0.41.0's `bh config validate` passed again.

What was run, on 2026-11-28 and 2026-11-29, with a scratch `HOME` and `BH_HOME`, in throwaway uv
tool directories, and never against GitHub or PyPI's copy of this release (nothing was
published): the tag form, against a local clone of this repository with a local tag on a commit
that simulated the version bump, installed `beadhive` and `beadhive-gascity` from that one
commit; `bh config set work.runtime gascity` then loaded the entry point, and `python -m
beadhive_gascity city-config` printed the template. Locally built wheels of both packages
installed together the same way. A wheel of the package with `beadhive` 0.41.0 from PyPI was
refused at resolution (`depends on beadhive>=0.42.0`). **Not run:** either command against
GitHub or PyPI, an install on a real host's tool directory, and a loop or city with such an
install (the sandbox runs below installed the built wheels with `pip install --no-deps
--target`).

Requirements: Linux (the only platform tested; see
[A turn that stays in flight on purpose](#a-turn-that-stays-in-flight-on-purpose) for what
differs elsewhere), Gas City 1.5.1 (the only version tested), tmux, bd 1.3.0 or later (bh's
minimum; 1.3.0 and 1.3.4 were tested), and a seat program on the loop's `PATH`.

## Enable it

1. **A disposable city first.** Use a city that has never had your hive added as a rig.
2. **Add the template to the city.** Print what to add, filled in for the interpreter that has
   bh and this package:

   ```sh
   "$(dirname "$(readlink -f "$(command -v bh)")")/python" -m beadhive_gascity city-config
   ```

   It prints a `[providers.bh-seat]` block for `city.toml` and the `agents/bh-seat/agent.toml`
   file. Paste both into the city (it writes nothing), keep the city on tmux (no `[session]
   provider`, or `provider = "tmux"`), then restart the city yourself (`gc stop`, `gc start`; read
   the first warning above). If you set `spool_dir` below, pass the same `--spool`.
3. **Configure the hive.** On the hive's existing `managed_repos` entry. At the top level of the
   host's config it applies to every hive on the host. Either form breaks a 0.41.0 `bh` that reads
   the same config ([Try it beside your installed bh](#try-it-beside-your-installed-bh)):

   ```yaml
   work:
     runtime: gascity
   plugins:
     gascity:
       city_path: /abs/path/to/city    # required
   ```

   `bh config set work.runtime gascity` and `bh config set plugins.gascity.city_path /abs/path`
   write the top level instead.
4. **Check it.** `bh hive ready` from the hive checkout reports whether `work.runtime` resolves.
   `bh work loop` also runs the runtime's pre-claim check, which refuses (with no bead written)
   when `city_path` has no `city.toml`, the city is not on tmux, the template directory is
   missing, the spool directory exists but is not yours alone (0700), its filesystem cannot make
   hard links (the start gate needs them), `gc` is not on `PATH`, or the seat program is not on
   `PATH`.
5. **Run a loop.** `bh work loop <epic>`. Watch `gc session list` in the city; each turn appears
   as a `bh-…` session and is closed when it ends.

### Settings (`plugins.gascity`)

| Key | Default | Meaning |
|---|---|---|
| `city_path` | none (required) | absolute path of the city directory |
| `template` | `bh-seat` | the agent template whose provider runs the session program |
| `gc_binary` | `gc` | the gc program |
| `spool_dir` | `$BH_HOME/gascity/spool` | session inputs; must match the provider's `--spool` |
| `state_dir` | `$BH_HOME/seat-manager` | the seat manager's records and logs |
| `hold_after_result` | `600` | seconds the manager stays up after recording, so closing the session is an ordinary stop |
| `soft_linger` | manager default (6 s) | wait after a SIGINT-only stop; raise it with gc's `shutdown_timeout` |
| `gc_timeout` | `120` | seconds one gc command may take (`gc session new` took about 15-17 s) |
| `start_timeout` | `300` | seconds a turn may wait for its seat manager to start before it fails with the reason; `0` waits for ever |
| `baml_required` | `false` | the per-role launch checks of `bh work loop --baml-required` |
| `pass_env` | `[]` | further environment variable names the seat needs |

The block is checked by the package's schema: an unknown key or a wrong type is refused by
`bh config set` / `bh config validate`, naming the key and never the value. Settings never enable
the runtime; `work.runtime` does. Do not put secrets in them.

## Turn it off

Set `work.runtime` back to `local` (or remove it) for the hive, then restart `bh work loop`. The
loop's shutdown leaves gc sessions running (the runtime is adoptable), so stop any that are still
up with `gc session close <alias>` (`gc session list` shows them; their aliases start with
`bh-`). Their claims are released by lease expiry and `bd reclaim`. Then delete the spool
files, which may still hold the seat environment, and the start gates:

```sh
rm -f "${BH_HOME:-$HOME/.beadhive}"/gascity/spool/*.json "${BH_HOME:-$HOME/.beadhive}"/gascity/spool/*.gate
```

(or the same two patterns under your `spool_dir`, if you set one). Before an older `bh` reads
this config again, remove the `plugins.gascity` settings too (see
[Try it beside your installed bh](#try-it-beside-your-installed-bh)).

To remove a side-by-side trial, stop its sessions as above and then delete the trial's own
directories (its `UV_TOOL_DIR`, `UV_TOOL_BIN_DIR`, `BH_HOME` and `GIT_WORKSPACE`). Do not run a
`uv tool` command for it without the trial's `UV_TOOL_DIR` and `UV_TOOL_BIN_DIR`: that changes
your real `bh` install.
Only if you installed the package into your real `bh` tool, `uv tool install --force
'beadhive[otel]'` (without `--with`) reinstalls `bh` without it. That also drops every other
package you had added with `--with` (name them again on the same command), and it installs
`beadhive` from PyPI, which can change your `bh` version. Remove the `bh-seat` provider and
agent template from the city if you added them.

## What was tested

Run on 2026-11-28 in the offline bwrap sandbox (`~/scratch/gc-sandbox`, own subdirectory
`work/gcrt`): Gas City 1.5.1 (build 4f698fe2), tmux 3.8, Dolt 2.3.5, bd 1.3.0 and bd 1.3.4, on a
split-storage city (work class in the city's bd store, the rest in sqlite) with direct beads
transport. The bh hive was a separate scratch git repository with its own bd store; gc never saw
it. Seats were stand-ins (`tests/fixtures/stub_seat.py` and the conformance kit's seat), no model.
gc ran its supervisor detached (no systemd user instance in the sandbox).

| Run | Result |
|---|---|
| `bh work loop` turn, seat finishes `done` (bd 1.3.0, and again on bd 1.3.4) | **passed**. Pass 1: bh claimed the child (`in_progress`, assignee `dev/gctest`) and dispatched it; gc logged `op=start … template=bh-seat`. The seat manager ran in the gc tmux pane and wrote `bh.outcome.<session>` (status `done`) on the bead; pass 3 harvested `done`. The runtime then closed the session and retired its spool entry; no session or process was left. |
| Cancellation turn: hanging seat, `work.dispatch.max_run_seconds: 40` | **passed**. Each turn was cancelled at the cap: the loop called `cancel()`, the session close sent the manager SIGHUP, the manager sent the seat SIGTERM, recorded the killed run (rung `signal`, `terminal_reason: sigterm`, exit 143) and the loop wrote cause `run_cancelled` (`dispatch:run_cancelled`), then re-dispatched a fresh turn. 6 cancelled turns in one 40-pass loop, each in its own gc session started once. |
| Restart adoption | **passed**. A first loop dispatched a turn whose seat waits and stopped after 10 passes (`session_left_for_adoption`); the gc session and seat kept running. A second loop's first pass reported `adopted` (`session_adopted`, age 85 s) with no second `schedule()`; after the seat was released, pass 3 harvested `done`. The seat started exactly once. |
| Strict conformance kit, `--loop` | **passed** (`GO`) after one fix: the first run failed `restarted_session_keeps_session_id`, because a second `schedule()` with the same session id was refused; it now starts nothing and answers from that session's record. All ten checks, including `loop_drives_one_turn`, passed against the real city with the kit's bd store. |
| `gc doctor` with bd 1.3.0 and 1.3.4 | Same result for both: 89 passed, 6 warnings, 2 failed (`order-firing-current`: scheduled orders are stale; `beads-role`: not set in git config). It warned `beads store running on BdStore fallback … bd context is unreachable` for both versions, with the city stopped; no version-compatibility warning appeared, so whether a direct connection falls back because of `version_compat` was not observed. |

Turns that never start (bh-u7ywc3), run on 2026-11-28 in the same sandbox (own subdirectory
`work/gcstuck`, same versions, bd 1.3.0, cap off unless named), first with the code before the
fix, then with it:

| Run | Before | After |
|---|---|---|
| Provider command whose interpreter lacks the package and then waits at a python prompt (`python3.12 -I -i -m beadhive_gascity.session`), so the pane stays up | **stuck**: gc listed the session `active` for all 25 passes (217 s); the bead stayed in flight with its claim heartbeated | **ended** at the 60 s `start_timeout` set for the run: cause `run_failed`, reason `no seat manager started … within 60s …; gc lists it as active. Check the city's [providers.bh-seat] command …`; gate `ended`, gc session closed, pane gone (a second run with the final wording: the same, and `gc session peek <alias>` showed the python prompt while the pane was up) |
| The same interpreter without `-i` (the pane exits) | ended after about 75 s, when gc stopped listing the session (`session died during startup`) | the same, now through the gate |
| A slow start: the provider command sleeps 90 s before the real program, `start_timeout` 60 | not run | **ended** at 60 s (gc listed it `creating`, then `asleep`); the session program run by hand afterwards under the same alias exec'd nothing (no seat manager state appeared) |
| Spool directory 0777 before the loop | the bead was **claimed**, then `schedule()` refused it: left `in_progress`, assignee set, `dispatch:run_failed`, reason `session inputs not written (InsecureSpool)` | **refused before any claim**: `bh work loop` exited 1 at startup with `gascity: spool directory … is group- or world-accessible`; the bead stayed `open`, unassigned |
| Normal turn, stand-in seat finishes `done` (default `start_timeout`) | passed (table above) | **passed**: harvested `done` on pass 3; the gate reads `started` by the manager's pid |
| Cancellation turn, `max_run_seconds: 40` | passed (table above) | **passed**: 5 turns cancelled at rung `signal`, each with a killed-run record (exit 143) and cause `run_cancelled`, each in its own session with its own `started` gate |

After review, the stall, the normal turn and the cancellation were run again on the final code,
with the same results (stall ended at 60 s; `done` on pass 3; 5 turns cancelled at `signal`). Two
more runs: a provider command whose `--spool` names another, empty directory ended on pass 4
(`gc session … is gone and no seat manager ran for it`); and a wrapper that records what the
session program would decide showed that, in a real gc tmux pane, the pane's own process proves
the session is its own while a child of it (as a seat would be) does not.

A started session whose manager dies before it takes its lock, the pid checks (alive, zombie,
reaped, another host, unknown pid), the race between the end and a late start (both orders), a gc
that is down at the deadline or the cancel, an exec failure and `gc session new` failing after its
session started are covered by unit tests only.

Things seen on the way that a tester will see too:

- `gc session new` returns before the session runs; gc's start call takes about 14-17 s. A turn
  that ends inside that window (a stand-in seat that finishes at once) is logged by gc as a failed
  or stale start (`session died during startup`, `stale_async_start`) because the runtime closes
  the session as soon as the result is recorded. The result was recorded and harvested in every
  such run.
- A loop pass took 8-18 s in the sandbox, mostly bd calls; the runtime adds one `gc session list`
  per in-flight turn per pass.
- gc 1.5.1 started a replacement session under the same alias after one `gc session close` in an
  earlier probe; in the loop runs above no replacement appeared. The self-closing path for a
  replacement is covered by unit tests only.

## Not verified

- A real model seat. Only stand-in seats ran; the stop ladder's graces come from stand-ins.
- Any session provider but tmux (`subprocess`, `acp`, `exec`, herdr): unsupported, and the
  pre-claim check refuses them.
- Any gc version but 1.5.1, and running on a host outside the bwrap sandbox (no systemd user
  supervisor there; gc ran its supervisor detached).
- A hive on bh's shared Dolt server, or a city whose work store is the hive's store.
- The install commands above against GitHub or PyPI (see what was run under
  [Try it beside your installed bh](#try-it-beside-your-installed-bh)), and a loop and city
  running as different users or with different
  `BH_HOME` values (the runtime and the session program must agree on the spool and state
  directories; set both explicitly if they might not).
- A city at its `max_active_sessions` limit and many concurrent turns. Whether 300 s is enough
  for `start_timeout` on a loaded host: the sandbox's starts took 14-17 s.
- `gc doctor` against a running city, a city with a gc-managed Dolt server, and bd 1.3.2 (the
  version Gas City's documentation names as tested).
