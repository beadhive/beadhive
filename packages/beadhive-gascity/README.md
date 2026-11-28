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
   `$GC_ALIAS` and execs `python -m beadhive.runtime.manager …`, so the seat manager is the pane
   process. The manager starts the seat (`work.dispatch.seat_command`, `bh-{role}` by default),
   holds its pipes and records the result on the bead (`bh.outcome.<session id>`), exactly as
   `LocalRuntime` would launch it.
3. Each pass, `observe()` reads the result back (`beadhive.runtime.manager.observe`). While
   there is none and a seat manager holds the session's lock, the turn is running, whatever gc
   says. Only when no manager holds it does the runtime ask `gc session list`: a session gc no
   longer lists fails the turn, and a gc that cannot answer leaves the turn running (a gc outage
   never releases a claim while a seat may still run).
4. On the first terminal answer the runtime closes the gc session and replaces the spool file
   with a tombstone. gc 1.5.1 sometimes starts a replacement session under the same alias after a
   close; that session finds the tombstone and closes itself, so nothing runs twice. If the close
   fails it is not retried after the harvest; the session then ends when the manager's
   `hold_after_result` expires and gc's relaunch finds the tombstone.
5. `cancel()` (the loop's wall-time cap, a lease loss) closes the session: on tmux that is a hard
   stop, the manager runs its stop ladder and records a killed run, and `cancel()` returns that
   record. It reports a stop only once it is confirmed: by the manager's record, or, when no
   manager ever ran, by gc no longer listing the session. If gc cannot list or close the
   session, or no record appears within 10 s of the close, `cancel()` raises; the loop keeps the
   turn in flight (its `error` rung) and tries the cancel again on a later pass, which closes
   again if the session is still open.
6. The runtime is adoptable: sessions outlive the loop, `close()` stops nothing, and a restarted
   loop adopts a live session from its persisted handle.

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

The runtime refuses (with no session started) a spool directory that is not a directory owned
by you with no group or other access, and writes through a fresh `O_EXCL | O_NOFOLLOW` temporary
file. The session program refuses to run a spool file that is a symlink, is not owned by you, or
is accessible to group or others, or that sits in such a directory.

In the pane, the manager and the seat get that environment plus gc's own `GC_*` variables
(including gc's `GC_INSTANCE_TOKEN`) and the terminal variables tmux sets. gc's `BEADS_*`/`BD_*`
values (its `BEADS_ACTOR`, `BEADS_DOLT_AUTO_START=0`, routing off) are dropped.

## Install (from a release)

The package is not on PyPI. Install it into the **same** environment as the `bh` on `PATH`,
because the loop claims beads through a `bh work next` subprocess:

```sh
# from a wheel attached to the release
uv tool install --force 'beadhive[otel]' --with ./beadhive_gascity-0.1.0-py3-none-any.whl

# or from the release tag's source
uv tool install --force 'beadhive[otel] @ git+https://github.com/beadhive/beadhive.git@<tag>' \
  --with 'beadhive-gascity @ git+https://github.com/beadhive/beadhive.git@<tag>#subdirectory=packages/beadhive-gascity'
```

Neither install command was run on a real host; the sandbox installed the built wheels with
`pip install --no-deps --target`.

Requirements: Gas City 1.5.1 (the only version tested), tmux, bd 1.3.0 or later (bh's minimum;
1.3.0 was tested), and a seat program on the loop's `PATH`.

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
3. **Configure the hive.** On the hive's existing `managed_repos` entry (or at the top level for
   the host):

   ```yaml
   work:
     runtime: gascity
   plugins:
     gascity:
       city_path: /abs/path/to/city    # required
   ```

   Or `bh config set work.runtime gascity` and `bh config set plugins.gascity.city_path /abs/path`.
4. **Check it.** `bh hive ready` from the hive checkout reports whether `work.runtime` resolves.
   `bh work loop` also runs the runtime's pre-claim check, which refuses (with no bead written)
   when `city_path` has no `city.toml`, the city is not on tmux, the template directory is
   missing, `gc` is not on `PATH`, or the seat program is not on `PATH`.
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
files, which may still hold the seat environment: `rm -f "$BH_HOME"/gascity/spool/*.json` (or
your `spool_dir`; `~/.beadhive` when `BH_HOME` is unset). Uninstall with
`uv tool install --force 'beadhive[otel]'` (without `--with`). Remove the `bh-seat` provider and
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
- The install commands above, and a loop and city running as different users or with different
  `BH_HOME` values (the runtime and the session program must agree on the spool and state
  directories; set both explicitly if they might not).
- A city at its `max_active_sessions` limit, a session gc could not start at all after
  `gc session new` returned, and many concurrent turns.
- `gc doctor` against a running city, a city with a gc-managed Dolt server, and bd 1.3.2 (the
  version Gas City's documentation names as tested).
