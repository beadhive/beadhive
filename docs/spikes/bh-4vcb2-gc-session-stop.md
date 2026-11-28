# Spike `bh-4vcb2` — how does Gas City 1.5.1 start, stop and restart a session?

**Bead:** `bh-4vcb2` · **Seat:** `dev/gcstop` · **Type:** research-only (no product code)
**Feeds decision on:** `bh-gp4mf` (the seat manager's cancel design), `bh-1kvun` (Gas City
runtime package), epic `bh-not6v`

Run on 2026-11-27 and 28 on the x86_64 Linux factory (kernel 6.12.111). Gas City 1.5.1
(`4f698fe2`), bd 1.3.0, Dolt 2.3.5, tmux 3.8, herdr 0.9.1, Python 3.13.5.

## Question

Can a seat manager that Gas City launches as a session program stop its seat and record a
result within what Gas City allows? For each session provider that runs offline: which signals
arrive, in what order, to which processes, how long until SIGKILL, what is configurable, what
happens to stdin, stdout and identifiers, and what gets restarted. This does not test a real
model CLI, the seat manager itself, or hosts with a systemd user manager.

## Method

**Basis labels.** **M** (measured) was observed in the sandbox; the name after it is a run id,
and the appendix maps every run id to its command. **D** (documented only) comes from upstream
docs or from reading the Gas City `v1.5.1` source, and was **not** observed. The source was
downloaded for reading only and never built or run. Nothing from the older `bh-kp64s.1` spike
(v1.4.2, source read) is reused as a measurement.

**Sandbox.** `~/scratch/gc-sandbox/run-sandbox.sh` (`bwrap`; see `bh-tc117`) with the default
bd 1.3.0 and the split-storage city. Each run restores a clean copy of the city, runs in one
sandbox invocation, and uses a manually created session, a pool session, or a bead slung to a
disposable git rig with its own bead store. No model, credential or network.

**Stand-in session program** (`probe.py`). It logs its boot environment, stdio, terminal and
parent processes, then forks probes so a signal's reach can be told apart:

| Probe | Process group, session, parent | Stands for |
|---|---|---|
| `leader` | as gc started it | the seat manager |
| `child` | same group, child | a plain subprocess |
| `owngrp` | own group, child | |
| `ownsess` | **own session**, child | **a seat spawned with `start_new_session=True`** |
| `orphan_grp` | same group, reparented | |
| `orphan_sess` | own session, reparented | an escaped descendant |

Each one blocks every catchable signal and reads them with `sigtimedwait`, which logs the
sender. By default none exits, so only SIGKILL ends it. A separate observer holds a `pidfd` per
process and logs the moment of death. "SIGKILL" below means a process that handles every
catchable signal died, with no exit of its own logged; SIGKILL cannot be observed directly.

**Providers.** Run: `tmux` (default), `subprocess`, `acp` (the stand-in answers the ACP
handshake), `exec` (stand-in script `exec_probe.py`) and `herdr` (a copy of the host binary in
the sandbox folder; its ELF interpreter link was recreated inside the sandbox only, and the
launcher was not changed). Not run: `k8s`, `ssh`, `t3bridge`, `hybrid`; `auto` only routes
between tmux and ACP and was not run as itself.

**Where this host differs from a real one.** `gc supervisor install` failed (no systemd user
manager), and `gc start` ran a detached supervisor instead (M, every run). Its environment held
`GC_SUPERVISOR_PRESERVE_SESSIONS_ON_SIGNAL=1` (M `sup_tmux`), which the generated systemd unit
also sets (D). The unit uses `KillMode=process`, `Restart=always` and `RestartSec=5s` (D), so a
real host would restart a dead supervisor by itself. Not covered: that restart, `systemctl`
stop or restart, logout without lingering, reboot, cgroup or OOM kills, `GC_AGENT_SLICE` (wraps
tmux panes in a systemd scope, D), and launchd. In the sandbox, orphans reparent to `bwrap`.

**`gc status` "partial status".** It did not affect these results: no measurement uses
`gc status` output (they use the probe logs, gc's logs and `gc session list`). The status
command limits each runtime call to 50 ms and reports partial status past that (D,
`cmd/gc/status_provider.go`). That this caused the lines seen here was not tested.

## Evidence

### 1. Two phases: an optional interrupt, then the provider's stop

**Which operations send an interrupt first** (M; `*_ops`, `*_cs_*`, `*_sup`, `rig_tmux`,
`dm_scaledown`):

| Operation | Interrupt before stop? | Providers measured |
|---|---|---|
| `gc stop`, `gc restart`, `gc supervisor stop`, manual session | **yes** | all five |
| `gc stop`, **pool session** (fixed demand, or a real slung bead) | **no** | all five (real bead: tmux only) |
| `gc stop --force` | **no** | all five |
| `gc session close`, `kill`, `suspend`, `reset` | **no** | all five (`subprocess` and `acp` too) |
| `gc runtime drain-ack` | **no** | all five |
| Pool demand falls to 0 ("orphaned" drain) | **no** | tmux only |
| `gc session submit --intent interrupt_now` | **interrupt only, no stop** | all five |

- `gc runtime drain` without an ack sent no signal in the 75 s watched (M `tmux_ops_a`).
- On a pool scale-down, the stop began about 140 s after demand became 0 (M `dm_scaledown`).
- Closing the bead that had been slung to a rig pool did **not** stop its session in the 240 s
  watched (M `rig_tmux`). The stand-in never claimed the bead.
- Suspend, reset and drain-ack are asynchronous: the supervisor does the stop, and its signals
  usually arrived seconds after the command returned. On tmux and `exec`, `close` and `kill`
  run the stop from the CLI process; on `subprocess` and `acp` the supervisor, which holds the
  session, sends the signal (M).
- Provider families gemini, codex and kimi get an Escape key instead of the interrupt on
  `interrupt_now` (D, `internal/session/submit.go`). The stand-in had no family.

### 2. Signals, order, reach and time to SIGKILL, per provider

All values are M unless marked (runs `*_cs_manual`, `*_cs_pool`, `*_ops`, `*_sup`, `spx_*`;
tmux runs include `tmux_citystop`, `cs_pool`, `early_tmux`; times from `gaps.py`). The stop
sequence was the same for a session stop and a city or supervisor stop.

| | `tmux` (default) | `herdr` | `subprocess` | `acp` | `exec` |
|---|---|---|---|---|---|
| Interrupt | SIGINT from the terminal (C-c) | SIGINT from the terminal | SIGINT from supervisor | SIGINT from supervisor | `interrupt` op (gc tries the `exec` op first) |
| Interrupt reaches | foreground group | foreground group | session's group | session's group | whatever the script does |
| Stop targets: one process or a group | **selected process tree plus same-group processes**, including other groups and sessions (per-PID signals, D) | the pane's terminal session, including other groups in it | **process group** | **process group** | script-defined |
| Stop sequence | SIGHUP (terminal hangup) to leader; same ms SIGTERM to the other targets; +2.0 s SIGKILL them and SIGTERM leader; +2.0 s SIGKILL leader | SIGHUP; +0.26 s SIGTERM; +0.26 s SIGKILL | SIGTERM to group; +5.0 s SIGKILL **only if the tracked process is still alive** | as `subprocess`; stdin closes at SIGTERM | one `stop` op; the script decides every signal |
| Leader, first signal to death | 4.00–4.01 s (n=28) | 0.53 s (n=18) | 5.0 s (`exec` form) | not measured in `exec` form | script-defined |
| `child`, same group | signalled | signalled | signalled | signalled | script-defined |
| `owngrp` | signalled | signalled | **never at stop** | **never at stop** | script-defined |
| `ownsess` (**the seat**) | **SIGTERM from gc at the leader's SIGHUP; SIGKILL +2.0 s** (n=31) | **never signalled; survives** | **never at stop** | **never at stop** | script-defined |
| `orphan_grp` | signalled | signalled | signalled | signalled | script-defined |
| `orphan_sess` | **not signalled at stop** | not signalled | not signalled | not signalled | script-defined |
| Later orphan sweep | **yes** | **no** | **yes** | **no** | **no** |

- **tmux seat timing is the tight limit.** The seat is signalled directly by gc, in the same
  millisecond as the manager's SIGHUP, and is killed 2.0 s later. The manager outlives it by
  2.0 s. The manager gets SIGHUP, SIGCONT, then SIGTERM; after SIGHUP its terminal writes fail
  with `EIO` (M `tmux_citystop`).
- **The default `sh -c` wrapper breaks `subprocess` and `acp` stop.** gc ran
  `sh -c '<command>'` and the shell stayed as the tracked parent. SIGTERM ended the shell, gc
  logged the stop as `success`, no SIGKILL followed, and **all six processes survived
  `gc stop`**, which exited 0 (M `sp_cs_manual`, `acp_cs_manual`). With
  `start_command = "exec python3 …"` the program is the tracked process, and the group was
  killed 5.0 s after SIGTERM (M `spx_cs_manual`, `spx_ops`; `subprocess` only).
- **A leader that exits during the interrupt window leaks its descendants on tmux.** The leader
  exited 0.2 s after SIGINT. gc's stop then failed (`provider_error`, "unexpected pane process
  state") and signalled nothing more; `owngrp` and `ownsess` got no signal at all, and all five
  probes survived a `gc stop` that exited 0 (M `cs_fastexit`). In contrast, a leader that
  exited 0.1 s after the **stop's** SIGHUP did not leak: gc had captured the process tree first,
  and still signalled and killed every probe in it (M `early_tmux`).
- **Orphan sweep (tmux and `subprocess` only).** The supervisor later finds processes by the
  session id in their environment and ends them one at a time: SIGTERM, then SIGKILL 5.0 s
  later. It ran after close, kill, reset and self-exit, and before relaunching an id (after a
  suspend, the tmux run showed it at wake). It did **not** reach `orphan_sess` after
  `gc stop` in the 6–20 s watched before each sandbox ended (M). For
  `acp`, `exec` and `herdr`, no reap was logged in any run, and leftovers stayed alive. The
  mechanism ("by `GC_SESSION_ID`") is from the log lines (`session=<id>`), the source (D) and
  the recorder control below.
- **A detached helper without the id escapes (tmux, M `rec_tmux`).** A double-forked,
  `setsid` process that did `exec` with `GC_SESSION_ID` removed received **no signal** and
  survived `close`, `kill`, a second `close` and `gc stop`. `orphan_sess`, which still had the
  id, was swept after close.
- `herdr` signalled the pane's terminal session, including `owngrp` (M `he_cs_manual`).

### 3. `exec` provider calls

The signals a session gets under `exec` are entirely the script's. These bound the **script
calls**, not the session. The upstream doc states TERM then KILL after 2 s, with 120 s for
`start` and 30 s for other calls (D).

| Hung call (M) | Observed |
|---|---|
| `stop` via `gc session close` | SIGTERM to the call's process group at 29.99 s, script dead 2.00 s later; its TERM-ignoring child **survived**; the command failed with `context deadline exceeded` (`exhang_stop_close`) |
| `stop` via `gc stop` | same 30 s and 2 s; `gc stop` still exited 0 and printed "City stopped." with **the session alive** (`exhang_stop_city`) |
| `interrupt` via `gc stop` | gc abandoned it when the city deadline forced the stop (4.9 s), then called `stop`; the hung call was ended at 30 s + 2 s (`exhang_int_city`) |

- **An adapter must seed identity metadata.** With a script that returned nothing for
  `get-meta GC_SESSION_ID` / `GC_INSTANCE_TOKEN`, gc rolled the new session back ("live runtime
  belongs to another session") and the program was left running (M, first
  `exhang_stop_close` attempt; its log was overwritten by the valid rerun). The script now
  stores those values from the start environment. The exec doc does not state this.
- My script's `stop` (TERM, wait 2 s, KILL) watched the `sh` wrapper and so reproduced the
  same leak. That is a property of the stand-in script, not of gc.

### 4. What can be configured

| Setting | Effect | Basis |
|---|---|---|
| `[daemon] shutdown_timeout` (default `5s`) | length of the interrupt phase: **honoured**, but the real window is shorter | M `cs_t12`, `*_cs_t12` |
| `gc stop --force` | skips the interrupt | M |
| tmux 2 s, `subprocess`/`acp` 5 s, orphan sweep 5 s | no setting found; source constants | M values; D "constant" |
| herdr 0.26 s + 0.26 s | belongs to herdr's pane close; no gc setting found | M values; D |
| `exec` call deadlines 30 s / 120 s | source constants | M 30 s; D 120 s |
| `shutdown_timeout = "0s"`, per-agent `drain_timeout` (5m), `drift_drain_timeout` (2m) | | D only |

Time from the interrupt to the start of the stop:

| `shutdown_timeout` | tmux | herdr | `subprocess` | `acp` | `exec` (op to op) |
|---|---|---|---|---|---|
| `5s` | 4.57–5.02 s | 4.95–5.01 s | **3.33**–5.01 s | 4.75–5.01 s | 4.81–4.97 s |
| `12s` (one sample each) | 10.37 s | 11.97 s | 11.85 s | 11.99 s | 11.86 s |

The supervisor starts its own `shutdown_timeout` timer when it cancels the city, **before** the
interrupt is sent, and then forces the stop ("did not exit within … forcing shutdown", M). Time
gc spends before the interrupt comes out of the window. **There is no guaranteed minimum**; the
3.33 s sample was a stop with three sessions. A longer timeout did not change the tmux or herdr
stop gaps (M).

### 5. stdin and stdout

| Provider | stdin (does it stay open?) | stdout, stderr | Text gc sends (M) |
|---|---|---|---|
| tmux | the pane's terminal; open until the stop's hangup | the same terminal | startup text typed ~17 s after boot; nudges and submits typed in (a nudge arrives wrapped in `<system-reminder>`); hangup gives EOF |
| herdr | the pane's terminal; open until the stop's hangup | the same terminal | startup text (within a second of boot), nudge and submit typed in |
| `subprocess` | **not open**: `/dev/null` (EOF at once) | `/dev/null` | nothing arrived for nudge or submit |
| `acp` | pipe carrying JSON-RPC; open until the stop, or until the supervisor dies | stdout is the protocol pipe; stderr a pipe | startup text as `session/prompt`; nudge text not seen in the watch; `interrupt_now` sent SIGINT then failed ("ACP provider does not own session") |
| `exec` | script-defined; gc gives the session no pipe (stand-in: `/dev/null`). The script call's own stdin carries the start config | script-defined (stand-in: a file) | `nudge` op, from `gc nudge poll` or the submit command |

On `subprocess`, stdin EOF is the normal state, so EOF cannot mean "stop".

### 6. Restart and identity

| After (manual session) | Result (M) | Id | Providers |
|---|---|---|---|
| program exits by itself, including `lifecycle = "one_shot"` with exit 0 | **restarted**: tmux 82 s after exit, `acp`/`exec`/`herdr` 56–57 s, `subprocess` 48 s and 30 s | same | all five |
| `session kill` | relaunched 6–28 s after the command (tmux and `subprocess` sweep leftovers first) | same | all five |
| `suspend` | stays stopped until `wake` | same | all five |
| `reset` | relaunched, continuation epoch +1 | same | all five |
| `gc supervisor stop` then `gc start`; `gc restart` | relaunched | same | all five |
| `session close` | normally gone; see the anomaly below | | all five |

- A long-lived (not one-shot) tmux session that exited 0 was also restarted
  (M `ex_manual_long0`). `exec` receives `lifecycle: "one_shot"` in the start config (M), which
  the doc says marks a command expected to exit; the manual session was still restarted.
- On tmux self-exit, nothing but a terminal SIGHUP to the same group happened for 56–61 s.
  Then the sweep ran, then the relaunch.
- **Pool sessions (tmux only).** While demand stayed at 1, an exit led to a session with a
  **new** id: 91 s later for a one-shot, 10–38 s for a program exiting 1; five boots in 220 s
  and no quarantine (M `ex_pool_oneshot0`, `ex_pool_long1`). Once demand was 0, an exited
  one-shot was **not** restarted in about 170 s (M `dm_oneshot_done`). For a rig pool with a
  real bead, `gc stop` then `gc start` produced a **new** session id (M `rig_tmux`).
- **Unexplained: a replacement after `close`.** In some operation runs, a new program with a
  **new** session id but the **same alias and session name** booted during a
  `gc session close`: `sp_ops` 4 times, `acp_ops`, `ex_ops` and `he_ops` once each,
  `tmux_ops_a` and `spx_ops` none. I did not find the cause.

**What survives a relaunch under the same id** (M; 38 pairs of boots across all runs):

- **Unchanged:** working directory; `GC_SESSION_ID`, `GC_SESSION_NAME`, `GC_ALIAS`,
  `GC_AGENT`, `BEADS_ACTOR`, `GC_TEMPLATE`, `GC_DIR`, `GC_CITY*`, `GC_SESSION_ORIGIN`, and the
  other `GC_*`, `BEADS_*`, `BD_*` and `GT_*` keys present. In a rig session these include
  `GC_RIG`, `GC_RIG_ROOT`, `BEADS_DIR` and `GC_BEADS_SCOPE_ROOT` (one boot per id there, so
  their persistence across a same-id relaunch was not compared).
- **Changed every time:** `GC_INSTANCE_TOKEN`, `BEADS_HOLDER_TOKEN` (equal to it in the boots
  inspected), `GC_RUNTIME_EPOCH` (+1).
- **Changed sometimes:** `GC_CONTINUATION_EPOCH` (+1 on reset, on relaunch after self-exit, and
  after supervisor death on `subprocess`/`acp`), `TMUX*`, `HERDR_*`.

### 7. Supervisor signals and restart

| Event (M `sup_tmux`, `sp_sup`, `acp_sup`, `ex_sup`, `he_sup`) | tmux, `exec`, herdr | `subprocess` | `acp` |
|---|---|---|---|
| SIGTERM to supervisor ("preserve_sessions") | session not signalled; next `gc start` **adopts** it | not signalled at once; **not adopted**: a new program starts | stdin closes; **not adopted**: a new program starts |
| SIGKILL to supervisor | same, adopted | same as SIGTERM | same as SIGTERM |
| Old program afterwards | same process | the sweep SIGTERMs the wrapper; the program **ran alongside its replacement under the same `GC_SESSION_ID`** until a later sweep killed it | never reaped: **still running at the end**, alongside later copies |
| `gc supervisor stop --wait`, `gc restart` | interrupt, window, stop; relaunched on next start | same | same |

## Verdict — **GO**, for tmux only, with limits

A seat manager can stop a seat and keep a result on tmux if it is designed for a hard stop of
**2 seconds for the seat and 4 for itself**, with no earlier warning. A gentle window exists
only on some paths and its length is not guaranteed. **The cooperative step (up to 60 s) does
not fit.** `herdr`, `subprocess` and `acp` should not be supported as they behaved here, and
`exec` is only as good as a script that nobody has written yet.

## Recommendation

This is design advice from the measurements. **No seat manager was built or tested.** Times for
a real seat come from `bh-a7so.7` and were **not** re-measured: cooperative clean exit about
38 s, hard-rung envelope 0.09 s, envelope after SIGTERM about 0.63 s.

1. **Provider.** Support tmux; have `bh-1kvun` refuse the others. herdr gives the manager
   0.53 s and never signals the seat. `subprocess` and `acp` leak under the default wrapper and
   can run two copies after a supervisor death. `acp` does not fit a program that does not
   speak ACP.
2. **Launch** the manager so it is the tracked process (`start_command = "exec …"`; required on
   `subprocess`, harmless elsewhere).
3. **Keep the seat a direct child in its own session**, as `LocalRuntime` does. On tmux, that
   is what lets gc stop the seat even if the manager misbehaves. Do not detach the seat.
4. **Before spawning the seat, handle SIGINT, SIGHUP and SIGTERM.** Without a SIGHUP handler,
   the manager dies on the first stop signal. The first signal starts one cancel. Later signals
   may only shorten its deadline. Never send SIGINT to the seat; the terminal's C-c did not
   reach `ownsess`.
5. **Do not use stdin or stdout as a channel.** Ignore typed text, do not treat EOF as stop,
   and survive `EIO`/`EPIPE`. Log to a file.
6. **Two ladders**, not `LocalRuntime`'s graces (cooperative 60, hard 5, envelope 3,
   terminate 5 s). Starting values, to be confirmed with a real seat:
   - **Soft** (first signal SIGINT; the seat is untouched): skip cooperative. Send the hard
     control request, wait at most 1 s, SIGTERM the direct child, wait at most 1 s for the
     envelope, then SIGKILL the group. That is about 2 s of waiting, inside the 3.33 s smallest
     window seen. Record the result.
   - **Hard** (SIGHUP or SIGTERM first, or during soft): this is the **normal** case, since pool
     sessions, `--force`, close, kill, suspend, reset and drain give no SIGINT. On tmux, gc has
     already sent the seat SIGTERM, so skip the stdin steps, hold the pipes and read the
     envelope. SIGKILL the seat's group by about 1.5 s. Have the local record on disk by 2.5 s
     and finish well before 4 s. Whether a second SIGTERM from the manager disturbs a real
     seat's envelope is not verified.
7. **Never exit while the seat's group is alive.** An exit during the interrupt window disables
   gc's cleanup (`cs_fastexit`).
8. **Record locally first.** `fsync` a write-once local record, then write the bead. How long
   the bead write takes was not measured, so do not assume it fits in 4 s. If it does not
   finish, the next manager start or the runtime's `observe` must publish the local record.
   A detached recorder can finish it sooner (the escaping shape in `rec_tmux`, started before
   the stop). It must have its own deadline, because nothing in gc will stop it.
9. **Make relaunch safe.** gc relaunches an exited manual session under the same id, may create
   a new id with the same alias, and on `subprocess`/`acp` can run two copies. Key on the
   **loop's** session id, never on the gc id or alias. Take an exclusive file lock for that id.
   If a result exists or the lock is held, start no seat. If a seat was started, the lock is
   free and there is no result, record a crash instead of starting again. The runtime should
   close the gc session once it has the result.
10. **Manager SIGKILLed.** During a tmux stop, the seat is in gc's tree and dies 2 s before
    the manager. If the manager dies on its own, do not rely on gc: after a self-exit,
    `ownsess` was untouched for about a minute, then swept (tmux and `subprocess` only), and a
    `gc stop` before the sweep left it running. Keep a watchdog (`process_watchdog.py`) or
    state the limit.
11. **Operator setting.** `shutdown_timeout = "15s"` widens the soft window for manual
    sessions (12 s gave 10.4–12.0 s). It does nothing for the other stop paths.
12. **`interrupt_now` and a city stop look the same** (both start with SIGINT). Treating SIGINT
    as cancel means `interrupt_now` cancels the seat. Document that.

**Cannot be guaranteed:**

- any warning before a stop, or any minimum length for the interrupt window;
- the cooperative step completing;
- a result in beads before the manager is killed (4 s on tmux, 0.5 s on herdr), or any record
  at all after SIGKILL, OOM, reboot or a whole-cgroup kill;
- a priced envelope: the seat has 2 s after SIGTERM on tmux, which exceeds the earlier 0.63 s
  figure but was not tested with a real seat under load;
- gc cleaning up anything detached from the session, or anything at all on `herdr`, `exec`
  and `acp` after the fact;
- one live program per session id (`subprocess`, `acp`);
- that "City stopped." or exit 0 means the processes are gone.

For `bh-1kvun`: do not take exit status as proof of a stop; close the session after the result;
and test the pool shape, which gets no interrupt.

## Nothing outside the sandbox was written

Checked after the last run:

1. **Mounts** (`./run-sandbox.sh bash /sandbox/work/gcstop/mounts.sh`): the only writable
   disk-backed mounts are `/sandbox` (the sandbox folder) and the home path (the sandbox's
   `home/`). Other writable mounts are private `tmpfs`, `/proc` and device mounts. Writes to
   `/usr`, `/nix`, `/etc` and `/sandbox/tools` failed as read-only. `/data`,
   `/home/linuxbrew` and the host's `~/.local` are absent. The only network device is `lo`.
2. **Launcher unchanged:** its only writable binds are `--bind "$D" /sandbox` and
   `--bind "$D/home" "$HOME"`; its modification time (2026-11-27 20:08:48 UTC) predates the
   claim of this bead.
3. **Host traces:** `~/.gc`, `~/.config/herdr/sessions/gc-probe`, `/sandbox`,
   `/tmp/tmux-<uid>/gc-probe`, `/tmp/gc-subprocess-<uid>` and `/tmp/gascity-subprocess` do not
   exist on the host. The host's herdr interpreter link still dates from 2026-08-13.

This is an isolation and spot check, not a diff of the host filesystem; other agents and live
services write to the host at the same time. Outside the sandbox runs, I wrote scripts into
the sandbox folder (and copied the herdr binary there), this report, and session scratch files
(including the Gas City source download). One of my own scenario batches was stopped by exact
PID after checking its parent chain. Another sandbox was running on the host and was not
touched. No process was signalled by name or pattern, and neither `bd compact` nor
`bd flatten` ran. Afterwards the sandbox's `work/city` and `home/` were restored to the state
found. Probe logs and gc logs remain in `work/gcstop/runs/` and `work/gcstop/logs/`.

## Not verified

- A real model CLI or the seat manager: envelope timing, a second SIGTERM, raw terminal mode.
- Bead-write latency from inside a stopping session.
- A systemd or launchd host (see Method), host reboot, OOM or cgroup kill.
- SIGKILL sent directly to the session program (a self-exit was the nearest case).
- `k8s`, `ssh`, `t3bridge`, `hybrid`, and `auto` as a router.
- `acp` in `exec` form (its 5 s SIGKILL after SIGTERM is D only); `subprocess` supervisor
  restart in `exec` form.
- `exec`: the 120 s `start` deadline and deadlines of other calls; a real shipped adapter.
- Stop by config drift, provider change, idle timeout, maximum session age, or a pool drain
  while the session holds claimed work; `request-restart`; the crash-loop limit
  (`max_restarts`, default 5 per hour, D).
- Pool behaviour on providers other than tmux, except `gc stop`.
- The cause of the replacement session after `close`, and of the `gc status` lines.
- The detached recorder on any provider but tmux, or one started during a stop.
- bd 1.4 and Dolt 2.4 or later (excluded by scope).

## Appendix A — run ids and commands

Host commands run from `~/scratch/gc-sandbox/work/gcstop`. `run.sh <log> <script> [args]`
restores the clean city and home and runs one scenario in one sandbox. Timelines:
`./brief.py <run>` (`--stdin` adds typed input). Section 2 and 4 ranges: `./gaps.py` (the
`exec` and 12 s interrupt-window values for `exec` were read from the `op` events with
`brief.py`). Survivors are the `=== survivors` list at the end of each `logs/<log>.log`.

| Run id | Command |
|---|---|
| `tmux_citystop` | `cd ../.. && ./run-sandbox.sh /sandbox/work/gcstop/s01_tmux_citystop.sh` (before `run.sh` existed) |
| `tmux_ops_a` | `./run.sh ops_tmux_a s02_session_ops.sh tmux_ops_a tmux nudge interrupt kill suspend reset close drain drainack reqrestart` |
| `cs_t12` | `./run.sh cs_t12 s03_citystop.sh cs_t12 tmux probe manual 12s -` |
| `cs_force` | `./run.sh cs_force s03_citystop.sh cs_force tmux probe manual - - --force` |
| `cs_fastexit` | `./run.sh cs_fastexit s03_citystop.sh cs_fastexit tmux probe manual - '{"probe":{"on":{"SIGINT":{"code":0,"delay":0.2}}}}'` |
| `cs_pool` | `./run.sh cs_pool s03_citystop.sh cs_pool tmux poolp pool - -` |
| `sup_tmux` | `./run.sh sup_tmux s04_supervisor.sh sup_tmux tmux` |
| `early_tmux` | `./run.sh early_tmux s06_earlyexit.sh early_tmux tmux close kill` |
| `ex_manual_long0` (tmux) | `./run.sh ex_manual_long0 s05_exits.sh ex_manual_long0 tmux manual exiter 0 170` |
| `ex_manual_oneshot0` (tmux) | `… s05_exits.sh ex_manual_oneshot0 tmux manual oneshot 0 150` |
| `ex_pool_oneshot0` (tmux) | `… s05_exits.sh ex_pool_oneshot0 tmux pool oneshot 0 220` |
| `ex_pool_long1` (tmux) | `… s05_exits.sh ex_pool_long1 tmux pool failer 1 220` |
| `sp_*`, `acp_*`, `ex_*`, `he_*` (`_cs_manual`, `_cs_t12`, `_cs_pool`, `_cs_force`, `_ops`, `_sup`, `_ex_manual`) | `./chain.sh sp subprocess`, `./chain.sh acp acp`, `./chain.sh ex exec:/sandbox/work/gcstop/exec_probe.py`, `./chain.sh he herdr` |
| `spx_cs_manual` | `./run.sh spx_cs_manual s07_citystop_execform.sh spx_cs_manual subprocess probe manual - -` |
| `spx_ops` | `./run.sh spx_ops s08_ops_execform.sh spx_ops subprocess kill close` |
| `exhang_stop_close` | `./run.sh exhang_stop_close s09_exec_hang.sh exhang_stop_close '{"stop":"hang"}' close` |
| `exhang_stop_city` | `… s09_exec_hang.sh exhang_stop_city '{"stop":"hang"}' citystop` |
| `exhang_int_city` | `… s09_exec_hang.sh exhang_int_city '{"interrupt":"hang"}' citystop` |
| `dm_scaledown` | `./run.sh dm_scaledown s10_demand.sh dm_scaledown tmux poolp - 420` |
| `dm_oneshot_done` | `./run.sh dm_oneshot_done s10_demand.sh dm_oneshot_done tmux oneshot 30 200` |
| `rig_tmux` | `./run.sh rig_tmux s11_rig.sh rig_tmux tmux` |
| `rec_tmux` | `./run.sh rec_tmux s12_recorder.sh rec_tmux tmux` |

The four provider sets ran with the `chain.sh` listed below. Some runs used a larger
`GCSTOP_TIMEOUT`. A first smoke run and one tmux operations run that was cut off at the tool
time limit are not used as evidence. The scripts grew during the spike: the listings are the
final versions. Later additions were per-template modes (after `tmux_citystop`), gc log lines
in the observer (after the first tmux city stops), ACP replies, the `herdr` setup, identity
seeding in `exec_probe.py` (after the invalid first `exec` attempt) and the recorder (last
run). `brief.py` and `gaps.py` were made location-independent after the runs.

## Appendix B — scripts

All live in `~/scratch/gc-sandbox/work/gcstop/` (`/sandbox/work/gcstop/` inside the sandbox).
`setup-base.sh` builds the clean copy that `run.sh` restores.

### `setup-base.sh`

```bash
#!/usr/bin/env bash
# HOST side, from the sandbox folder. Starting point: the stopped split-storage city that
# work/init.sh + work/split-setup.sh build with the default bd 1.3.0. Records the edits used to
# make work/gcstop-base (typed as commands during the spike, not re-run as this file).
set -euo pipefail
S="$(cd "$(dirname "$0")/../.." && pwd)"; cd "$S/work/city"
python3 - <<'PY'
s = open("pack.toml").read().replace('\n[[named_session]]\ntemplate = "mayor"\nmode = "always"\n', '')
open("pack.toml", "w").write(s)
c = open("city.toml").read()
c = c.replace('[providers.claude]', '''[providers.probe]
command = "python3"
args = ["/sandbox/work/gcstop/probe.py"]
prompt_mode = "none"
ready_delay_ms = 0
process_names = ["python3"]
supports_acp = true

[providers.claude]''')
open("city.toml", "w").write(c)
PY
for a in probe oneshot exiter failer poolp; do
  mkdir -p agents/$a; printf 'provider = "probe"\nmax_active_sessions = 8\n' > agents/$a/agent.toml
done
printf 'lifecycle = "one_shot"\n' >> agents/oneshot/agent.toml
mkdir -p "$S/work/gcstop-base"; cp -a "$S/work/city" "$S/home" "$S/work/gcstop-base/"
```

### `run.sh`

```bash
#!/usr/bin/env bash
# HOST side: restore the clean city and home, then run ONE scenario in ONE sandbox.
#   work/gcstop/run.sh <logname> <scenario-script> [args...]
set -euo pipefail
S="$(cd "$(dirname "$0")/../.." && pwd)"
rm -rf "$S/work/city" "$S/home"
cp -a "$S/work/gcstop-base/city" "$S/work/city"; cp -a "$S/work/gcstop-base/home" "$S/home"
mkdir -p "$S/work/gcstop/logs"; log="$S/work/gcstop/logs/$1.log"; shift
timeout "${GCSTOP_TIMEOUT:-1500}" "$S/run-sandbox.sh" "/sandbox/work/gcstop/$1" "${@:2}" >"$log" 2>&1 || echo "sandbox rc=$?"
grep -v 'run-sandbox /sandbox\|bwrap --unshare' "$log" | tail -40 | cut -c1-260
```

### `chain.sh`

```bash
#!/usr/bin/env bash
# One provider's set. args: <short-name> <provider>
G="$(dirname "$0")"; R=$G/run.sh; n=$1; p=$2
GCSTOP_TIMEOUT=500 $R ${n}_cs_manual s03_citystop.sh ${n}_cs_manual $p probe manual - -
GCSTOP_TIMEOUT=500 $R ${n}_cs_t12 s03_citystop.sh ${n}_cs_t12 $p probe manual 12s -
GCSTOP_TIMEOUT=500 $R ${n}_cs_pool s03_citystop.sh ${n}_cs_pool $p poolp pool - -
GCSTOP_TIMEOUT=500 $R ${n}_cs_force s03_citystop.sh ${n}_cs_force $p probe manual - - --force
GCSTOP_TIMEOUT=1500 $R ${n}_ops s02_session_ops.sh ${n}_ops $p nudge interrupt kill suspend reset close drainack
GCSTOP_TIMEOUT=900 $R ${n}_sup s04_supervisor.sh ${n}_sup $p
GCSTOP_TIMEOUT=500 $R ${n}_ex_manual s05_exits.sh ${n}_ex_manual $p manual oneshot 0 150
```

### `lib.sh`

```bash
# Sourced INSIDE the sandbox. One scenario = one sandbox invocation.
G=/sandbox/work/gcstop; CITY=/sandbox/work/city
newrun() { # newrun <name> [mode-json]
  RUNDIR=$G/runs/$1; rm -rf "$RUNDIR"; mkdir -p "$RUNDIR/beats"; ln -sfn "$RUNDIR" $G/run
  [ -n "${2:-}" ] && echo "$2" > "$RUNDIR/mode.json"
  : > $HOME/.gc/supervisor.log 2>/dev/null
  python3 $G/observer.py & OBS=$!
}
mark() { python3 -c 'import json,sys,time;print(json.dumps({"t":round(time.monotonic(),3),"src":"scenario","pid":0,"ev":"MARK","what":" ".join(sys.argv[1:])}))' "$@" >> $G/run/events.jsonl; }
step() { mark "begin $*"; echo "=== $*"; timeout 300 "$@" 2>&1 | grep -v 'tmux state cache' | tail -25; local rc=${PIPESTATUS[0]}; echo "rc=$rc"; mark "end rc=$rc $*"; }
waitlive() { # waitlive [n] [seconds]: wait until n leader boots have been logged
  local n=${1:-1} i
  for i in $(seq 1 $(( ${2:-120} * 2 ))); do
    local c; c=$(grep -c "\"ev\": \"boot\"" $G/run/events.jsonl 2>/dev/null); [ "${c:-0}" -ge "$n" ] && return 0; sleep 0.5
  done; echo "waitlive: no boot #$n"; return 1
}
use_provider() { # use_provider <tmux|subprocess|acp|exec:...> : rewrite [session] in city.toml
  if [ "$1" = herdr ]; then # a copy of the host's herdr; its ELF interpreter path is recreated INSIDE the sandbox
    mkdir -p /home/linuxbrew/.linuxbrew/lib && ln -sfn /lib64/ld-linux-x86-64.so.2 /home/linuxbrew/.linuxbrew/lib/ld.so
    export PATH=/sandbox/work/herdr:$PATH; mark "herdr=$(herdr --version 2>&1 | head -1)"; echo "$(herdr --version 2>&1 | head -1)"
  fi
  if [ "$1" = acp ]; then # the stand-in must speak ACP: merge {"acp": true} into every mode entry
    python3 -c 'import json,os,sys
p=sys.argv[1]; m=json.load(open(p)) if os.path.exists(p) else {}
for k in set(m)|{"*","probe","oneshot","exiter","failer","poolp"}: m.setdefault(k,dict(m.get("*",{})))["acp"]=True
json.dump(m,open(p,"w"))' $RUNDIR/mode.json
  fi
  python3 - "$1" <<'PY'
import re,sys
p="/sandbox/work/city/city.toml"; s=open(p).read()
s=re.sub(r"\n# gcstop-session begin.*?# gcstop-session end\n","\n",s,flags=re.S)
open(p,"w").write(s.rstrip("\n")+f'\n\n# gcstop-session begin\n[session]\nprovider = "{sys.argv[1]}"\n# gcstop-session end\n')
PY
}
waitstarted() { # waitstarted [n] [seconds]: wait until gc logs n finished session starts
  local n=${1:-1} i c
  for i in $(seq 1 $(( ${2:-180} * 2 ))); do
    c=$(grep -c "op=start .*session=.*outcome=success" $HOME/.gc/supervisor.log 2>/dev/null); [ "${c:-0}" -ge "$n" ] && { mark "start #$n logged done"; return 0; }; sleep 0.5
  done; echo "waitstarted: no start #$n"; grep "session lifecycle" $HOME/.gc/supervisor.log | tail -5; return 1
}
endrun() { # keep gc's own logs next to the probe events
  cp $HOME/.gc/supervisor.log $RUNDIR/supervisor.log 2>/dev/null; cp $CITY/.gc/events.jsonl $RUNDIR/gc-events.jsonl 2>/dev/null
  echo "=== survivors"; ps -eo pid,ppid,pgid,sid,etimes,cmd | grep -E "probe.py|tmux|exec_probe" | grep -v grep; return 0
}
nstarts() { grep -c "op=start .*session=.*outcome=success" $HOME/.gc/supervisor.log 2>/dev/null; true; }
spawn() { # spawn <template> <alias>
  local n; n=$(nstarts); step gc session new "$1" --no-attach --alias "$2"; waitstarted $((n + 1)) && sleep 4
}
op() { mark "=== OP $*"; step "$@"; }
daemon_set() { # daemon_set <key> <toml-value>
  printf '\n[daemon]\n%s = %s\n' "$1" "$2" >> $CITY/city.toml
}
poolon() { # make <template> a pool with demand for one session (pool-managed, not created by hand)
  printf 'scale_check = "echo 1"\n' >> $CITY/agents/$1/agent.toml
}
execform() { # the tracked process is the program itself instead of an `sh -c` wrapper around it
  printf 'start_command = "exec python3 /sandbox/work/gcstop/probe.py"\n' >> $CITY/agents/$1/agent.toml
}
```

### `probe.py`

```python
#!/usr/bin/python3
"""bh-4vcb2 stand-in session program. Logs what a session program receives; never calls a model.

Roles: leader, plus five probes it forks so a signal's reach can be told apart:
  child        same process group, descendant
  owngrp       setpgid (new group), descendant
  ownsess      setsid (new session), descendant   <- shape of a seat the seat manager spawns
  orphan_grp   double fork, same group, reparented
  orphan_sess  double fork + setsid, reparented
All block every catchable signal and drain them with sigtimedwait, so each delivery is logged
with its sender, and only SIGKILL can end them (unless run/mode.json says otherwise).
"""
import json, os, select, signal, stat, sys, time

RUN = os.path.realpath("/sandbox/work/gcstop/run")
EV = os.path.join(RUN, "events.jsonl")
BEATS = os.path.join(RUN, "beats")
try:
    ALL = json.load(open(os.path.join(RUN, "mode.json")))
except OSError:
    ALL = {}
# mode.json is {"<GC_TEMPLATE or *>": {"on": {...}, "exit_after": s, "exit_code": n, ...}}
MODE = ALL.get(os.environ.get("GC_TEMPLATE", ""), ALL.get("*", {}))


def log(role, ev, **kw):
    rec = {"t": round(time.monotonic(), 3), "src": role, "pid": os.getpid(), "ev": ev, **kw}
    fd = os.open(EV, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
    os.write(fd, (json.dumps(rec) + "\n").encode())
    os.close(fd)


def cmdline(pid):
    try:
        return open(f"/proc/{pid}/cmdline", "rb").read().replace(b"\0", b" ").decode()[:200].strip()
    except OSError:
        return "?"


def ancestry():
    out, pid = [], os.getppid()
    while pid > 0 and len(out) < 6:
        out.append([pid, cmdline(pid)])
        try:
            pid = int(open(f"/proc/{pid}/stat").read().rsplit(")", 1)[1].split()[1])
        except OSError:
            break
    return out


def fdinfo(n):
    try:
        st = os.fstat(n)
        kind = next((k for k, f in (("tty/chr", stat.S_ISCHR), ("pipe", stat.S_ISFIFO),
                    ("socket", stat.S_ISSOCK), ("file", stat.S_ISREG)) if f(st.st_mode)), "other")
        return {"kind": kind, "isatty": os.isatty(n), "target": os.readlink(f"/proc/self/fd/{n}")}
    except OSError as e:
        return {"kind": "closed", "err": str(e)}


def acp_reply(chunk):
    """Answer just enough ACP (initialize, session/new, session/prompt) to count as a session."""
    for line in chunk.splitlines():
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if "id" in msg and "method" in msg:
            result = {"initialize": {"serverInfo": {"name": "gcstop"}},
                      "session/new": {"sessionId": "gcstop-acp-1"}}.get(msg["method"], {"stopReason": "end_turn"})
            os.write(1, (json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": result}) + "\n").encode())


def emit(fd, text):
    if MODE.get("acp") and fd == 1:
        return
    try:
        os.write(fd, (text + "\n").encode())
    except OSError as e:
        log("leader", "write_failed", fd=fd, err=str(e))


def start_record(role):
    status = dict(l.split(":\t", 1) for l in open("/proc/self/status").read().splitlines() if ":\t" in l)
    log(role, "start", ppid=os.getppid(), pgrp=os.getpgrp(), sid=os.getsid(0),
        sigblk=status.get("SigBlk"), sigign=status.get("SigIgn"))


def serve(role):
    start_record(role)
    beat = os.open(os.path.join(BEATS, f"{role}.{os.getpid()}"), os.O_WRONLY | os.O_CREAT, 0o644)
    watch = signal.valid_signals() - {signal.SIGKILL, signal.SIGSTOP}
    began, ppid, eof = time.monotonic(), os.getppid(), role != "leader"
    while True:
        os.pwrite(beat, f"{time.monotonic():.3f}\n".encode(), 0)
        info = signal.sigtimedwait(watch, 0.02)
        if info is not None and info.si_signo != signal.SIGCHLD:
            name = signal.Signals(info.si_signo).name
            log(role, "signal", sig=name, si_code=info.si_code, si_pid=info.si_pid,
                sender=cmdline(info.si_pid) if info.si_pid else "kernel")
            if role == "leader":
                emit(1, f"GCSTOP-STDOUT-after-{name}")
            action = MODE.get("on", {}).get(name)
            if action is not None and (role == "leader" or MODE.get("probes_too")):
                time.sleep(action.get("delay", 0))
                log(role, "exit", code=action["code"], why=name)
                os._exit(action["code"])
        while True:
            try:
                if os.waitpid(-1, os.WNOHANG)[0] == 0:
                    break
            except ChildProcessError:
                break
        if os.getppid() != ppid:
            log(role, "reparented", old=ppid, new=os.getppid(), parent=cmdline(os.getppid()))
            ppid = os.getppid()
        if not eof and select.select([0], [], [], 0)[0]:
            try:
                data = os.read(0, 4096)
            except OSError as e:
                log(role, "stdin_error", err=str(e)); eof = True
            else:
                if data:
                    log(role, "stdin_data", data=data.decode("utf-8", "replace")[:600])
                    if MODE.get("acp"):
                        acp_reply(data.decode("utf-8", "replace"))
                else:
                    log(role, "stdin_eof"); eof = True
        if role == "leader" and "exit_after" in MODE and time.monotonic() - began >= MODE["exit_after"]:
            log(role, "exit", code=MODE.get("exit_code", 0), why="exit_after")
            os._exit(MODE.get("exit_code", 0))


def fork_probe(role, *, setpgrp=False, setsess=False, orphan=False):
    pid = os.fork()
    if pid:
        if orphan:
            os.waitpid(pid, 0)
        return
    if setsess:
        os.setsid()
    if orphan and os.fork():
        os._exit(0)
    if setpgrp:
        os.setpgid(0, 0)
    null = os.open("/dev/null", os.O_RDWR)  # probes must not hold or read the session's stdio
    for n in (0, 1, 2):
        os.dup2(null, n)
    serve(role)


def spawn_recorder():
    """A detached helper that did exec() with GC_SESSION_ID removed: double fork + setsid."""
    pid = os.fork()
    if pid:
        os.waitpid(pid, 0)
        return
    os.setsid()
    if os.fork():
        os._exit(0)
    null = os.open("/dev/null", os.O_RDWR)
    for n in (0, 1, 2):
        os.dup2(null, n)
    signal.pthread_sigmask(signal.SIG_BLOCK, signal.valid_signals() - {signal.SIGKILL, signal.SIGSTOP})
    env = {k: v for k, v in os.environ.items() if k != "GC_SESSION_ID"}
    os.execve("/usr/bin/python3", ["python3", __file__, "--serve", "recorder"], env)


def main():
    if sys.argv[1:2] == ["--serve"]:
        serve(sys.argv[2])
    os.makedirs(BEATS, exist_ok=True)
    inherited = {s.name: str(signal.getsignal(s)) for s in
                 (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT)}
    tty = None
    if os.isatty(0):
        import termios
        lflag = termios.tcgetattr(0)[3]
        tty = {"name": os.ttyname(0), "ISIG": bool(lflag & termios.ISIG),
               "ICANON": bool(lflag & termios.ICANON), "fg_pgrp": os.tcgetpgrp(0)}
        if MODE.get("raw"):
            import tty as ttymod
            ttymod.setraw(0)
    log("leader", "boot", argv=sys.argv, cwd=os.getcwd(), ancestry=ancestry(),
        inherited=inherited, tty=tty, fds={n: fdinfo(n) for n in (0, 1, 2)},
        env={k: v for k, v in sorted(os.environ.items())})
    signal.pthread_sigmask(signal.SIG_BLOCK, signal.valid_signals() - {signal.SIGKILL, signal.SIGSTOP})
    for s in signal.valid_signals() - {signal.SIGKILL, signal.SIGSTOP}:
        try:
            signal.signal(s, signal.SIG_DFL)
        except (OSError, ValueError):
            pass
    emit(1, f"GCSTOP-STDOUT-boot pid={os.getpid()}")
    emit(2, f"GCSTOP-STDERR-boot pid={os.getpid()}")
    if not MODE.get("no_probes"):
        fork_probe("child")
        fork_probe("owngrp", setpgrp=True)
        fork_probe("ownsess", setsess=True)
        fork_probe("orphan_grp", orphan=True)
        fork_probe("orphan_sess", setsess=True, orphan=True)
    if MODE.get("recorder"):
        spawn_recorder()
    serve("leader")


main()
```

### `observer.py`

```python
#!/usr/bin/python3
"""Not a gc child. Holds a pidfd on every probe pid and logs the exact moment each one dies."""
import json, os, select, time

RUN = os.path.realpath("/sandbox/work/gcstop/run")
EV = os.path.join(RUN, "events.jsonl")
fds, pos = {}, 0
GCLOG, gcpos = os.path.expanduser("~/.gc/supervisor.log"), 0
WANT = ("session lifecycle", "Sent interrupt", "did not exit", "quarantin", "crash", "orphan", "drain", "shutdown", "Preserving", "Adopt", "adopt", "stopped")
while True:
    if os.path.exists(EV):
        with open(EV) as f:
            f.seek(pos)
            while True:
                line = f.readline()
                if not line.endswith("\n"):
                    break
                pos = f.tell()
                r = json.loads(line)
                if r["ev"] == "start":
                    try:
                        fds[os.pidfd_open(r["pid"])] = (r["src"], r["pid"])
                    except ProcessLookupError:
                        pass
    if os.path.exists(GCLOG):
        with open(GCLOG, errors="replace") as f:
            if os.path.getsize(GCLOG) < gcpos:
                gcpos = 0
            f.seek(gcpos)
            while True:
                line = f.readline()
                if not line.endswith("\n"):
                    break
                gcpos = f.tell()
                if any(w in line for w in WANT) and "route recovery" not in line:
                    with open(EV, "a") as out:
                        out.write(json.dumps({"t": round(time.monotonic(), 3), "src": "gclog", "pid": 0, "ev": "gclog", "line": line.strip()[:260]}) + "\n")
    ready = select.select(list(fds), [], [], 0.01)[0] if fds else (time.sleep(0.01) or [])
    for fd in ready:
        role, pid = fds.pop(fd)
        rec = {"t": round(time.monotonic(), 3), "src": role, "pid": pid, "ev": "DIED"}
        with open(EV, "a") as out:
            out.write(json.dumps(rec) + "\n")
        os.close(fd)
```

### `exec_probe.py`

```python
#!/usr/bin/python3
"""bh-4vcb2 stand-in exec session provider. Logs every operation gc asks for.

run/exec-mode.json may set {"stop": "hang"} / {"interrupt": "hang"} to measure the deadline gc
puts on that call. Otherwise: start runs the command in a new session with stdin /dev/null and
stdout+stderr in a file; interrupt does nothing but log; stop is SIGTERM to that process group,
2 s, SIGKILL (a minimal script's choice, NOT something gc does).
"""
import json, os, signal, subprocess, sys, time

RUN = os.path.realpath("/sandbox/work/gcstop/run")
EV = os.path.join(RUN, "events.jsonl")
STATE = os.path.join(RUN, "exec-state")
try:
    MODE = json.load(open(os.path.join(RUN, "exec-mode.json")))
except OSError:
    MODE = {}
op, name, rest = sys.argv[1], (sys.argv[2] if len(sys.argv) > 2 else ""), sys.argv[3:]
QUIET = {"is-running", "process-alive", "list-running", "get-meta", "set-meta", "remove-meta", "get-last-activity", "peek", "is-attached"}


def log(ev, src="execop", **kw):
    rec = {"t": round(time.monotonic(), 3), "src": src, "pid": kw.pop("pid", os.getpid()), "ev": ev, "op": op, **kw}
    with open(EV, "a") as f:
        f.write(json.dumps(rec) + "\n")


def cmdline(pid):
    try:
        return open(f"/proc/{pid}/cmdline", "rb").read().replace(b"\0", b" ").decode()[:100].strip()
    except OSError:
        return "?"


def pidfile(n):
    return os.path.join(STATE, n, "pid")


def running(n):
    try:
        pid = int(open(pidfile(n)).read())
        return pid if open(f"/proc/{pid}/stat").read().rsplit(")", 1)[1].split()[0] != "Z" else None
    except (OSError, ValueError):
        return None


def hang():
    """Never finish: log each signal gc sends this call, with a TERM-ignoring child beside it."""
    watch = signal.valid_signals() - {signal.SIGKILL, signal.SIGSTOP}
    signal.pthread_sigmask(signal.SIG_BLOCK, watch)
    log("start", src="execop", pgrp=os.getpgrp(), ppid=os.getppid())
    kid = os.fork()
    if kid == 0:
        null = os.open("/dev/null", os.O_RDWR)
        for n in (0, 1, 2):
            os.dup2(null, n)
        log("start", src="execop-child", pgrp=os.getpgrp(), ppid=os.getppid())
    me = "execop-child" if kid == 0 else "execop"
    until = time.monotonic() + 150
    while time.monotonic() < until:
        info = signal.sigtimedwait(watch, 0.02)
        if info is not None and info.si_signo != signal.SIGCHLD:
            log("signal", src=me, sig=signal.Signals(info.si_signo).name, si_code=info.si_code,
                si_pid=info.si_pid, sender=cmdline(info.si_pid) if info.si_pid else "kernel")
    os._exit(0)


os.makedirs(STATE, exist_ok=True)
if op not in QUIET:
    log("op", name=name, args=rest, pgrp=os.getpgrp(), caller=cmdline(os.getppid()))
if MODE.get(op) == "hang":
    hang()
if op == "start":
    cfg = json.loads(sys.stdin.read())
    log("startcfg", name=name, keys=sorted(cfg), lifecycle=cfg.get("lifecycle"), command=cfg.get("command", "")[:200],
        nudge=cfg.get("nudge", "")[:120], process_names=cfg.get("process_names"), work_dir=cfg.get("work_dir"))
    if running(name):
        sys.exit("session already exists")
    os.makedirs(os.path.join(STATE, name), exist_ok=True)
    # gc reads identity back with get-meta; without GC_SESSION_ID / GC_INSTANCE_TOKEN it rolls the
    # create back ("live runtime belongs to another session"), so seed them from the start env.
    for k, v in cfg.get("env", {}).items():
        if k in ("GC_SESSION_ID", "GC_INSTANCE_TOKEN", "GC_RUNTIME_EPOCH"):
            open(os.path.join(STATE, "meta-" + name.replace("/", "_") + "-" + k), "w").write(v)
    env = dict(os.environ)
    for k, v in cfg.get("env", {}).items():
        env.pop(k, None)
        if v != "":
            env[k] = v
    out = open(os.path.join(STATE, name, "out"), "ab")
    p = subprocess.Popen(["sh", "-c", cfg.get("command") or "sleep 600"], cwd=cfg.get("work_dir") or None, env=env,
                         start_new_session=True, stdin=subprocess.DEVNULL, stdout=out, stderr=out)
    open(pidfile(name), "w").write(str(p.pid))
elif op == "stop":
    pid = running(name)
    if pid:
        log("script_signals", name=name, what="SIGTERM to group", target=pid)
        os.killpg(pid, signal.SIGTERM)
        end = time.monotonic() + 2
        while running(name) and time.monotonic() < end:
            time.sleep(0.02)
        if running(name):
            log("script_signals", name=name, what="SIGKILL to group", target=pid)
            os.killpg(pid, signal.SIGKILL)
elif op in ("is-running", "process-alive"):
    sys.stdin.read() if op == "process-alive" else None
    print("true" if running(name) else "false")
elif op == "list-running":
    for n in sorted(os.listdir(STATE)):
        if n.startswith(name) and running(n):
            print(n)
elif op in ("set-meta", "get-meta", "remove-meta"):
    path = os.path.join(STATE, "meta-" + name.replace("/", "_") + "-" + rest[0].replace("/", "_"))
    if op == "set-meta":
        open(path, "w").write(sys.stdin.read())
    elif op == "get-meta":
        print(open(path).read() if os.path.exists(path) else "", end="")
    elif os.path.exists(path):
        os.remove(path)
elif op == "nudge":
    log("nudge_text", name=name, data=sys.stdin.read()[:300])
elif op == "interrupt":
    pass
else:
    sys.exit(2)
```

### `s01_tmux_citystop.sh`

```bash
#!/usr/bin/env bash
# tmux: gc stop (graceful) on a fully started manual session.
. /sandbox/work/gcstop/lib.sh; cd $CITY; newrun ${RUNNAME:-tmux_citystop} "${MODE:-}"
use_provider "${PROVIDER:-tmux}"
step gc start
step gc session new probe --no-attach --alias p1
waitlive 1; waitstarted 1; sleep 5
mark "=== STOP UNDER TEST"
step gc stop ${STOPFLAGS:-}
sleep 8
endrun
```

### `s02_session_ops.sh`

```bash
#!/usr/bin/env bash
# One city, one session per stop path.  args: <runname> <provider> <op>...
. /sandbox/work/gcstop/lib.sh; cd $CITY; newrun "$1" "${MODEJSON:-}"; use_provider "$2"; shift 2
step gc start
for what in "$@"; do
  echo "################ $what"; a="w-$what"; spawn probe "$a" || continue; n=$(nstarts)
  case $what in
    nudge)     op gc session nudge "$a" "GCSTOP-NUDGE-TEXT"; sleep 12 ;;
    interrupt) op gc session submit "$a" "GCSTOP-SUBMIT-TEXT" --intent interrupt_now; sleep 25 ;;
    kill)      op gc session kill "$a"; sleep 75 ;;
    suspend)   op gc session suspend "$a"; sleep 40; step gc session list; op gc session wake "$a"; waitstarted $((n + 1)) 90; sleep 5 ;;
    reset)     op gc session reset "$a"; waitstarted $((n + 1)) 90; sleep 8 ;;
    close)     op gc session close "$a"; sleep 20 ;;
    drain)     op gc runtime drain "$a"; sleep 75; step gc session list; step gc runtime drain-check "$a" ;;
    drainack)  op gc runtime drain "$a"; sleep 5; op gc runtime drain-ack "$a"; sleep 45 ;;
    reqrestart) op gc runtime request-restart "$a"; sleep 75 ;;
  esac
  step gc session list
  mark "=== cleanup $what"; step gc session close "$a"; sleep 8
done
step gc stop
sleep 6
endrun
```

### `s03_citystop.sh`

```bash
#!/usr/bin/env bash
# args: <runname> <provider> <template> <manual|pool> <shutdown_timeout|-> <mode-json|-> [gc stop flags]
. /sandbox/work/gcstop/lib.sh; cd $CITY
m=""; [ "$6" != - ] && m="$6"; newrun "$1" "$m"; use_provider "$2"; tpl=$3; kind=$4; [ "$5" != - ] && daemon_set shutdown_timeout "\"$5\""; shift 6
[ $kind = pool ] && poolon $tpl
[ -n "${EXECFORM:-}" ] && execform $tpl
step gc start
[ $kind = manual ] && step gc session new $tpl --no-attach --alias w-stop
waitlive 1 150; waitstarted 1 90; sleep 5
step gc session list
mark "=== STOP UNDER TEST"
step gc stop "$@"
sleep 12
endrun
```

### `s04_supervisor.sh`

```bash
#!/usr/bin/env bash
# args: <runname> <provider>. One manual session through supervisor SIGTERM, SIGKILL, stop, and gc restart.
. /sandbox/work/gcstop/lib.sh; cd $CITY; newrun "$1"; use_provider "$2"
suppid() { gc supervisor status 2>&1 | sed -n 's/.*PID \([0-9][0-9]*\).*/\1/p' | head -1; }
alive() { echo "--- probe processes"; ps -eo pid,ppid,pgid,sid,etimes,cmd | grep "gcstop/probe.py" | grep -v grep | head -8; mark "alive-probes=$(ps -eo cmd | grep -c '^python3 /sandbox/work/gcstop/probe.py') supervisor=$(suppid)"; }
step gc start; spawn probe w-sup
S=$(suppid); echo "supervisor pid $S"; tr '\0' '\n' < /proc/$S/environ | grep PRESERVE
alive
mark "=== OP kill -TERM supervisor (pid $S)"; kill -TERM "$S"; sleep 20; alive
step gc start; sleep 45; step gc session list; alive
S=$(suppid); mark "=== OP kill -KILL supervisor (pid $S)"; kill -KILL "$S"; sleep 20; alive
step gc start; sleep 45; step gc session list; alive
mark "=== OP gc supervisor stop --wait"; step gc supervisor stop --wait; sleep 12; alive
mark "=== OP gc start after supervisor stop"; step gc start; sleep 60; step gc session list; alive
mark "=== OP gc restart"; step gc restart; sleep 60; step gc session list; alive
mark "=== OP gc stop"; step gc stop; sleep 12
endrun
```

### `s05_exits.sh`

```bash
#!/usr/bin/env bash
# args: <runname> <provider> <manual|pool> <template> <exit_code> [watch-seconds]: the session exits by itself 30 s after boot.
. /sandbox/work/gcstop/lib.sh; cd $CITY; tpl=$4
newrun "$1" "{\"$tpl\":{\"exit_after\":30,\"exit_code\":$5,\"no_probes\":false}}"; use_provider "$2"
[ $3 = pool ] && poolon $tpl
step gc start
[ $3 = manual ] && step gc session new $tpl --no-attach --alias w-exit
waitlive 1 150
sleep ${6:-200}
step gc session list
mark "boots=$(grep -c '"ev": "boot"' $RUNDIR/events.jsonl)"
step gc stop; sleep 8
endrun
```

### `s06_earlyexit.sh`

```bash
#!/usr/bin/env bash
# args: <runname> <provider> <op>...: the session program exits as soon as it is told to stop, while
# its probes ignore everything. Does gc still clean them up?
. /sandbox/work/gcstop/lib.sh; cd $CITY
newrun "$1" '{"probe":{"on":{"SIGHUP":{"code":0,"delay":0.1},"SIGTERM":{"code":0,"delay":0.1}}}}'; use_provider "$2"; shift 2
step gc start
for what in "$@"; do
  spawn probe "w-$what" || continue; op gc session $what "w-$what"; sleep 30
  mark "alive-after-$what=$(ps -eo cmd | grep -c '^python3 /sandbox/work/gcstop/probe.py')"
  ps -eo pid,ppid,pgid,sid,etimes,cmd | grep "gcstop/probe.py" | grep -v grep
  [ $what != close ] && step gc session close "w-$what"; sleep 15
done
step gc stop; sleep 8
endrun
```

### `s07_citystop_execform.sh`

```bash
#!/usr/bin/env bash
# exec-form variant of s03: same args
EXECFORM=1; . /sandbox/work/gcstop/lib.sh; cd $CITY
m=""; [ "$6" != - ] && m="$6"; newrun "$1" "$m"; use_provider "$2"; tpl=$3; kind=$4; [ "$5" != - ] && daemon_set shutdown_timeout "\"$5\""; shift 6
[ $kind = pool ] && poolon $tpl
[ -n "${EXECFORM:-}" ] && execform $tpl
step gc start
[ $kind = manual ] && step gc session new $tpl --no-attach --alias w-stop
waitlive 1 150; waitstarted 1 90; sleep 5
step gc session list
mark "=== STOP UNDER TEST"
step gc stop "$@"
sleep 12
endrun
```

### `s08_ops_execform.sh`

```bash
#!/usr/bin/env bash
# exec-form variant of s02: same args.
. /sandbox/work/gcstop/lib.sh; cd $CITY; newrun "$1" "${MODEJSON:-}"; use_provider "$2"; shift 2
execform probe
step gc start
for what in "$@"; do
  echo "################ $what"; a="w-$what"; spawn probe "$a" || continue; n=$(nstarts)
  case $what in
    nudge)     op gc session nudge "$a" "GCSTOP-NUDGE-TEXT"; sleep 12 ;;
    interrupt) op gc session submit "$a" "GCSTOP-SUBMIT-TEXT" --intent interrupt_now; sleep 25 ;;
    kill)      op gc session kill "$a"; sleep 75 ;;
    suspend)   op gc session suspend "$a"; sleep 40; step gc session list; op gc session wake "$a"; waitstarted $((n + 1)) 90; sleep 5 ;;
    reset)     op gc session reset "$a"; waitstarted $((n + 1)) 90; sleep 8 ;;
    close)     op gc session close "$a"; sleep 20 ;;
    drain)     op gc runtime drain "$a"; sleep 75; step gc session list; step gc runtime drain-check "$a" ;;
    drainack)  op gc runtime drain "$a"; sleep 5; op gc runtime drain-ack "$a"; sleep 45 ;;
    reqrestart) op gc runtime request-restart "$a"; sleep 75 ;;
  esac
  step gc session list
  mark "=== cleanup $what"; step gc session close "$a"; sleep 8
done
step gc stop
sleep 6
endrun
```

### `s09_exec_hang.sh`

```bash
#!/usr/bin/env bash
# args: <runname> <exec-mode-json> <citystop|close|kill>: the named provider call never returns.
. /sandbox/work/gcstop/lib.sh; cd $CITY; newrun "$1"; echo "$2" > $RUNDIR/exec-mode.json
use_provider "exec:$G/exec_probe.py"
step gc start; step gc session new probe --no-attach --alias w-hang; waitlive 1 150; waitstarted 1 90; sleep 5
mark "=== STOP UNDER TEST"
case $3 in citystop) step gc stop ;; *) step gc session $3 w-hang ;; esac
sleep 75
ps -eo pid,ppid,pgid,sid,etimes,cmd | grep -E "exec_probe" | grep -v grep
[ $3 = citystop ] || { echo '{}' > $RUNDIR/exec-mode.json; step gc stop; sleep 8; }
endrun
```

### `s10_demand.sh`

```bash
#!/usr/bin/env bash
# args: <runname> <provider> <template> <exit_after|-> <watch-seconds>
# A pool whose demand is 1 until the session has started, then 0 (as when its work is gone).
. /sandbox/work/gcstop/lib.sh; cd $CITY; tpl=$3
m=""; [ $4 != - ] && m="{\"$tpl\":{\"exit_after\":$4,\"exit_code\":0}}"; newrun "$1" "$m"; use_provider "$2"
echo 1 > $RUNDIR/demand; printf 'scale_check = "cat /sandbox/work/gcstop/run/demand"\n' >> $CITY/agents/$tpl/agent.toml
step gc start; waitlive 1 150; waitstarted 1 90; sleep 3
echo 0 > $RUNDIR/demand; mark "=== OP demand drops to 0"
sleep $5
step gc session list; mark "boots=$(grep -c '"ev": "boot"' $RUNDIR/events.jsonl)"
mark "=== OP gc stop"; step gc stop; sleep 8
endrun
```

### `s11_rig.sh`

```bash
#!/usr/bin/env bash
# args: <runname> <provider>. A disposable git repo as a rig with its own bead store; a real bead
# slung to a rig agent creates the demand; then city stop, city start, and the bead is closed.
. /sandbox/work/gcstop/lib.sh; cd $CITY; newrun "$1"; use_provider "$2"
rm -rf /sandbox/work/rig1; mkdir -p /sandbox/work/rig1
git -C /sandbox/work/rig1 init -q; git -C /sandbox/work/rig1 commit -q --allow-empty -m init
mkdir -p agents/rigw; printf 'dir = "rig1"\nprovider = "probe"\nmax_active_sessions = 2\n' > agents/rigw/agent.toml
step gc start
step gc rig add /sandbox/work/rig1 --name rig1 --prefix rg
step gc sling rig1/rigw "gcstop rig probe task"
waitlive 1 200; waitstarted 1 90; sleep 5
step gc session list
step bash -c 'cd /sandbox/work/rig1 && bd list --limit 10'
mark "=== STOP UNDER TEST"; step gc stop; sleep 12
mark "=== OP gc start again"; n=$(nstarts); step gc start; waitstarted $((n + 1)) 120; sleep 5; step gc session list
BEAD=$(cd /sandbox/work/rig1 && bd list --json --limit 20 2>/dev/null | python3 -c 'import json,sys; print(next(b["id"] for b in json.load(sys.stdin) if "rig probe" in b["title"]))')
echo "bead=$BEAD"; mark "=== OP bd close $BEAD"; step bash -c "cd /sandbox/work/rig1 && bd close $BEAD"
sleep 240; step gc session list
mark "boots=$(grep -c '"ev": "boot"' $RUNDIR/events.jsonl)"
mark "=== OP final gc stop"; step gc stop; sleep 8
endrun
```

### `s12_recorder.sh`

```bash
#!/usr/bin/env bash
# args: <runname> <provider>. Does a detached helper that exec'd without GC_SESSION_ID survive
# session close, session kill and city stop (including gc's later orphan sweep)?
. /sandbox/work/gcstop/lib.sh; cd $CITY; newrun "$1" '{"probe":{"recorder":true}}'; use_provider "$2"
census() { mark "alive-$1: $(for p in $(grep '"ev": "start"' $RUNDIR/events.jsonl | python3 -c 'import sys,json; [print(r["src"]+":"+str(r["pid"])) for r in map(json.loads,sys.stdin)]'); do [ -e /proc/${p#*:} ] && echo -n "$p "; done)"; }
step gc start
for what in close kill; do spawn probe "w-$what"; op gc session $what "w-$what"; sleep 90; census "after-$what"; [ $what = kill ] && step gc session close w-kill; sleep 40; done
spawn probe w-stop; op gc stop; sleep 20; census after-citystop
endrun
```

### `mounts.sh`

```bash
echo "== writable mounts inside the sandbox"; awk '$4 ~ /(^|,)rw(,|$)/ {print $2, $3}' /proc/self/mounts
echo "== write probes"; for d in /usr /nix /etc /sandbox/tools; do if touch $d/.gcstop-write-probe 2>/dev/null; then echo "$d WRITABLE"; else echo "$d read-only"; fi; done
echo "== host paths"; for d in /data /home/linuxbrew "$HOME/.local"; do [ -e $d ] && echo "$d present" || echo "$d absent"; done
echo "== network"; awk -F: 'NR>2 {gsub(/ /,"",$1); print $1}' /proc/net/dev
echo "== versions"; gc version; dolt version | head -1; tmux -V; python3 --version; uname -r
```

### `brief.py`

```python
#!/usr/bin/python3
"""brief.py <run>: compact timeline, seconds since the STOP/OP mark that precedes each row."""
import json, os, sys
HERE = os.path.dirname(os.path.abspath(__file__))
rows = sorted((json.loads(l) for l in open(f"{HERE}/runs/{sys.argv[1]}/events.jsonl")), key=lambda r: r["t"])
zero = rows[0]["t"]; who = {}
for r in rows:
    e = r["ev"]
    if e in ("write_failed", "start", "stdin_error"):
        continue
    if e == "stdin_data" and "--stdin" not in sys.argv:
        continue
    if e == "MARK":
        w = r["what"]
        if w.startswith("==="):
            zero = r["t"]; print(f"--- {w}")
        elif w.startswith("begin gc") and "session list" not in w:
            print(f'{r["t"]-zero:8.3f} cmd   {w[6:]}')
        elif w.startswith("end") and "session list" not in w and "status" not in w:
            print(f'{r["t"]-zero:8.3f} cmd   done {w[4:]}')
        continue
    if e == "boot":
        v = r["env"]; who[r["pid"]] = v.get("GC_ALIAS", "?")
        extra = f'BOOT {v.get("GC_ALIAS")} id={v.get("GC_SESSION_ID")} name={v.get("GC_SESSION_NAME")} token={v.get("GC_INSTANCE_TOKEN","")[:6]} epoch={v.get("GC_RUNTIME_EPOCH")} cont={v.get("GC_CONTINUATION_EPOCH")} origin={v.get("GC_SESSION_ORIGIN")}'
    elif e == "signal":
        extra = f'{r["sig"]:<8} from {"kernel" if r["si_pid"] == 0 else r["sender"][:60]}'
    else:
        extra = f'{e} ' + " ".join(f"{k}={v}" for k, v in r.items() if k not in ("t", "src", "pid", "ev"))
    print(f'{r["t"]-zero:8.3f} {r["src"]:<11} {r["pid"]:>6} {extra}'[:230])
```

### `gaps.py`

```python
#!/usr/bin/python3
"""gaps.py: min/max of the measured gaps over every run under runs/ (seconds, pidfd death times)."""
import glob, json, collections, os
G = collections.defaultdict(list)
def prov(run):
    for p, tag in (("sp_", "subprocess"), ("spx_", "subprocess-exec"), ("acp_", "acp"), ("he_", "herdr"), ("exhang", "exec")):
        if run.startswith(p):
            return tag
    if run in ("ex_cs_manual", "ex_cs_t12", "ex_cs_pool", "ex_cs_force", "ex_ops", "ex_sup", "ex_ex_manual"):
        return "exec"
    return "tmux"
os.chdir(os.path.dirname(os.path.abspath(__file__)))
for path in glob.glob("runs/*/events.jsonl"):
    run = path.split("/")[1]; tag = prov(run); t12 = run.endswith("t12")
    sig = collections.defaultdict(list); died = {}; opstart = {}
    for l in open(path):
        r = json.loads(l)
        if r["ev"] == "signal":
            sig[(r["src"], r["pid"])].append((r["t"], r["sig"], r.get("si_pid"), r.get("sender", "")))
        elif r["ev"] == "DIED":
            died[(r["src"], r["pid"])] = r["t"]
        elif r["ev"] == "op" and r.get("op") in ("interrupt", "stop"):
            opstart.setdefault(r["op"], []).append(r["t"])
    for (src, pid), s in sig.items():
        s.sort()
        end = died.get((src, pid))
        if src == "leader":
            for i, (t, name, spid, sender) in enumerate(s):
                if name == "SIGINT":
                    later = [x for x in s[i + 1:] if x[1] in ("SIGHUP", "SIGTERM") and x[0] - t < 15]
                    if later and tag != "exec":
                        G[(tag, "interrupt -> stop begins, shutdown_timeout=" + ("12s" if t12 else "5s"))].append(later[0][0] - t)
            if tag in ("tmux", "herdr"):
                hup = [x[0] for x in s if x[1] == "SIGHUP"]; term = [x[0] for x in s if x[1] == "SIGTERM"]
                if hup and term and 0 < term[0] - hup[0] < 4:
                    G[(tag, "leader SIGHUP -> SIGTERM")].append(term[0] - hup[0])
                    if end: G[(tag, "leader SIGTERM -> dead")].append(end - term[0])
                    if end: G[(tag, "leader SIGHUP -> dead")].append(end - hup[0])
        if src == "ownsess" and end:
            terms = [x for x in s if x[1] == "SIGTERM"]
            if terms:
                how = "orphan sweep" if end - terms[0][0] > 3 else "stop"
                G[(tag, f"ownsess SIGTERM -> dead ({how})")].append(end - terms[0][0])
        if src == "child" and tag in ("tmux", "subprocess-exec", "herdr") and end:
            terms = [x for x in s if x[1] == "SIGTERM"]
            if terms: G[(tag, "child SIGTERM -> dead")].append(end - terms[0][0])
    if run.startswith("exhang"):
        for (src, pid), s in sig.items():
            if src == "execop" and opstart:
                op = "stop" if "stop" in run else "interrupt"
                G[("exec", f"hung {op} call -> SIGTERM")].append(s[0][0] - opstart[op][0])
                if (src, pid) in died: G[("exec", f"hung {op} call SIGTERM -> script SIGKILLed")].append(died[(src, pid)] - s[0][0])
for k in sorted(G):
    v = G[k]; print(f"{k[0]:<16}{k[1]:<62} n={len(v):<3} min={min(v):7.3f} max={max(v):7.3f}")
```
