# Spike `bh-fs1xmp`: where the time goes in claim, assign, resume and approve

**Bead:** `bh-fs1xmp`, **Seat:** `dev/juno`, **Epic:** `bh-pzfw1w`, **Type:** measurement only
**Feeds:** `bh-moy9m0` and the decision `bh-vxez4h`

## Question

How much of `bh work claim`, `assign`, `resume` and `approve` (and of `submit` and `bounce`
without their validation) goes to Python start and imports, config and HQ reads, guards and
fence reads, bd calls, git and provisioning, state push or pull, and lock waits? Is a port of a
lifecycle command to Rust worth it, compared with the other ways of removing the same time?

## Method

All on the factory host (32 CPUs), 2026-12-25, installed `bh` 0.54.13 (Python 3.12), `bd` 1.4.0,
`dolt` 2.7.7. Evidence and scripts are in [artifacts/bh-fs1xmp/](artifacts/bh-fs1xmp/).

1. **Real commands** (`bhtrace.py` with `tracer/sitecustomize.py`). The wrapper runs the
   installed `bh` with its input, output, exit code and environment unchanged, and records
   names, durations, CPU time and load only. It traced lifecycle steps that were due anyway:
   one `resume` (mine), two `assign` and one `approve` (the coordinator's). Traces are in
   `traces/`. No write was made for the sake of measuring. **One or two samples per command.**
2. **Disposable hive** (appendix, `addhive.py`, `run.py`, `sitecustomize.py`). Own `HOME`,
   `BH_HOME`, server-mode store, `bd serve` and `file://` remotes, in a network namespace with
   loopback only, so it has no route to the live HQ. `single_pusher` on, `validate_cmd` `true`.
   Six repetitions of every verb, one at a time, run twice (load 9 to 21, and 21 to 30).
3. **Live hive, read-only** (appendix, `guardprobe.py`, `bdlive.py`, `servetime.py`): previews,
   single `bd` commands, the write-verb host checks in process, and single requests to
   `bd serve`.
4. **Calls per week** (`calls.py`): `bh work <verb>` in Bash tool calls of the Claude Code
   transcripts changed in the last 7 days (510 files), without `--help` and `--preview`.

Phases are exclusive: each instant counts once (import, then lock, guard, state push or pull,
else the innermost call). Figures for single calls are **inclusive** and nest, for example
`worktree.ensure` holds `uv sync`, `git` and `bd serve` requests; do not add them to phases.

The disposable hive is a **floor**, not factory time: no HQ and no writer-fence cutover, a tiny
store and config, a local remote, no parent molecule in the timed runs, no `uv sync` or
`just setup`, storage on tmpfs, uid 0 in a user namespace, and `BH_SKIP_SETUP_CHECK=1` and
`BH_WORKTREES_ALLOW_TMPFS=1` set.

## Evidence

### Real commands on the factory: measured, n=1 or 2

Seconds of wall time. "lab" is the median from the tables further down.

| Phase | resume | resume lab | assign A | assign B | assign lab | approve | approve lab |
|---|--:|--:|--:|--:|--:|--:|--:|
| samples | measured, n=1 | n=6 | measured | measured | n=6 | measured, n=1 | n=6 |
| load, 1 min (start, end) | 8, 14 | 12-20 | **36, 38** | 11, 11 | 9-20 | 12, 12 | 12-19 |
| **wall** | **29.15** | 5.72 | **25.66** | **17.15** | 4.82 | **7.62** | 4.32 |
| Python start, imports, exit | 3.26 | 2.86 | 4.87 | 2.97 | 3.20 | 2.72 | 2.72 |
| config reads | 0.12 | 0.18 | 0.22 | 0.10 | 0.20 | 0.09 | 0.18 |
| direct SQL (HQ) | 0.21 | - | 0.00 | 0.00 | - | 0.00 | - |
| guards and fence reads | 1.30 | 0.66 | 1.01 | 0.58 | 0.25 | 0.32 | 0.21 |
| bd processes and `bd serve` | 6.51 | 1.30 | 13.94 | 10.35 | 0.57 | 4.18 | 1.03 |
| git and provisioning, other processes | 1.72 | 0.12 | 4.45 | 2.55 | 0.23 | 0.04 | 0.02 |
| state push or pull | **14.63** | 0.36 | 0.44 | 0.23 | 0.24 | 0.00 | 0.00 |
| waiting on locks | 0.00 | 0.00 | 0.00 | 0.00 | 0.00 | 0.00 | 0.00 |
| other Python | 1.39 | 0.18 | 0.73 | 0.38 | 0.15 | 0.28 | 0.16 |

Assign A ran at an unusually high load (36 to 38). Assign B is the better guide.

**claim** has no traced real run. The one earlier reading is 22 s at load 10 to 22, with 14 s in
the pull and about 7 s in Python. The observed 7-day median is 31.1 s, so much of a typical claim
is still unexplained. **bounce** has none. **submit**: one traced real run (load 15,
163 s, of which validation 137 s) showed 3.7 s of Python start, imports and exit, a 1.0 s guard and
four `bd serve` ready requests in 2.5 s; validation is mixed into the other phases. That trace is
**not on the branch**, so these figures cannot be reproduced from it.

The traced `resume`, `assign` and `approve` are close to the observed 7-day medians (25.2, 17.6,
9.5 s). The lab was far below them. The difference in these traces is:

- **`GET /v0/beads/ready`** on a large store (next section): 1.2 to 8.8 s, under 0.2 s in the lab.
- **The pull** on resume: 14.6 s, 0.4 s in the lab.
- **Real provisioning** on assign: `worktree.ensure` twice, 5.4 to 8.0 s inclusive, with
  `uv sync` 1.3 to 2.0 s.
- **Live `bd` commands:** `bd gate list` 1.0 to 1.7 s each (twice in assign B), `bd gate
  resolve` 1.2 s on approve.
- **An HQ lease path on resume:** 2.05 s from the first `fnox` lookup to the end of `git fetch`,
  3.07 s to the claim write: 24 `fnox` lookups, 15 `ssh-keygen` checks, 80 SQL queries,
  `git ls-remote` and `git fetch`. It did not appear in assign or approve.
- **Python under load:** import is CPU-bound (CPU time equals wall time) and grows with load:
  2.2 to 2.7 s at load 8 to 12, 4.2 s at load 37, where all Python phases together were 5.8 s. Load
  therefore does not explain the earlier claim's "about 7 s in Python" at load 10 to 22. That
  figure is a remainder that includes `bd` work, and its cause is not known.

Two traces cannot show a typical value, a spread, how often the resume lease path runs, or
whether these commands (all on one hive, one evening) are representative. Differences under a
second or two between columns mean nothing.

### Why one command asks for ready work up to ten times

**Nothing in these commands needs ready work.** Opening a `BeadsSession` ends with a readiness
step, `GET /v0/beads/ready?limit=1`, after `/healthz` and `/v0/beads/context`
(`session.py`, `_negotiate`). Its answer is thrown away. All the requests are identical. There
are many because:

1. Every logical session is opened **twice**: `host_beads.resolve_session` calls
   `service.resolve`, which opens one session only to probe the endpoint, and the caller then
   opens its own.
2. A command opens **several logical sessions**: one for the lifecycle port, and a new one for
   **each** parent-link lookup in `worktree_state_adapters._read`.

In a disposable hive, `assign` and `claim` of a molecule child each made 10 negotiations, the
number the live traces of assign show (`callers/sitecustomize.py`, `session-callers.json`):

| Caller (logical session) | requests | What it needs from the session |
|---|--:|---|
| `work_lifecycle._select`: the command's own issue port | 2 | fresh reads of the bead, then the write |
| `worktree.ensure` of the epic container, via `_parent_link_base` | 2 | one fresh `get_issue` |
| `work_logic.refresh_epic_container`, via `integration_base` | 2 | the same parent link again |
| `work_logic.guard_container_refresh`, same route | 2 | the same parent link again |
| `worktree.ensure` of the bead's worktree, same route | 2 | the same parent link again |
| `work_review.open_session` (approve, bounce) | 2 | review reads and the gate write |

A standalone bead makes 4 (lifecycle port and one parent lookup), `approve` and `bounce` make 2,
live `resume` made 4. `submit` made 2 in the lab and 4 in the one traced real run (that trace is
not on the branch).

**Cost and server share** (one request at a time, load 10 to 12 on 32 CPUs, the quietest
available): `ready?limit=1` took 0.60 s median (0.54-0.68) in a first run of 8 and 0.66 s
(0.57-0.78) in a second, saved as `servetime.json`. `/healthz` and `/context` took 0.002 s; one
`get_issue` 0.08 s. The time is server work, not queueing: in the first run the shared
`dolt sql-server` used 0.97 CPU-seconds per request against 0.08 idle over 4 s, and `bd serve` 0.04.
**The first run's data was not saved**, so its figures, the CPU one included, cannot be reproduced
from the branch; the second run had other traffic on the server, so its CPU figure is not usable.
Under load 36 to 38 the same request averaged 0.88 s. `limit=1` does not make it cheap.

**Can one answer serve a whole command?** The ready answer is never read, so no stale value can
decide a claim or a gate. The safe changes are:

- **Share one session per command** (and drop the separate probe session). This reuses a
  connection, not an answer: every `get_issue` stays a fresh read. A molecule child goes from 10
  requests to 1. Two things to keep:
  - The ready request sits inside `_negotiate`'s retry-until-deadline loop. That loop absorbs a
    short failure at open for an endpoint with a startup deadline; the supervised service is opened
    with a deadline of now, so there a failure fails the open. Either way, a later read on a shared
    session no longer gets a fresh negotiation, and the change has to say what it does then.
  - `resolve` calls `status`, which calls `probe`. The command path therefore needs its own route
    that keeps the record, process and identity checks without opening a probe session, while
    `bh host beads start` and `status` keep the full probe.
- **Leave the ready request out of per-command negotiation,** keeping it in `bh host beads
  start` and `status`, which want to know the service can answer a query. `/context` already
  proves the token (401 without one; `/healthz` answers 200 without) and the identity of the
  store. What is lost: a service that answers `/context` but cannot query would fail at the
  command's first read instead of at open. Under `work.beads.route: api` both refuse. Under
  `api+cli-fallback` the fallback to `bd` would no longer trigger at open; that needs a test
  before this change.

Do not cache the parent link as part of this: it costs 0.08 s to read and a cached value could
outlive a re-parent.

### Phase tables: disposable hive, load 9 to 21

Seconds, median (min to max), six runs each. All runs exited 0. `claim` is after `assign`;
`claim fresh` had no `assign`; `claim again` re-attaches a held claim.

| Phase | assign | claim | claim fresh | claim again |
|---|--:|--:|--:|--:|
| load | 9-20 | 9-20 | 12-21 | 9-21 |
| **wall** | **4.82 (4.31-6.26)** | **5.75 (5.26-6.67)** | **5.96 (5.59-6.90)** | **4.82 (4.38-6.65)** |
| Python start, imports, exit | 3.20 (2.84-4.36) | 3.11 (2.73-3.60) | 3.21 (2.99-3.57) | 3.06 (2.71-3.73) |
| config reads | 0.20 (0.15-0.27) | 0.19 (0.17-0.34) | 0.17 (0.17-0.20) | 0.19 (0.17-0.30) |
| guards and fence reads | 0.25 (0.25-0.29) | 0.93 (0.86-1.06) | 0.92 (0.85-1.06) | 0.72 (0.63-1.24) |
| bd calls | 0.57 (0.54-0.63) | 0.95 (0.87-1.13) | 0.96 (0.93-1.22) | 0.31 (0.28-0.52) |
| git and provisioning | 0.23 (0.22-0.33) | 0.12 (0.10-0.15) | 0.27 (0.25-0.35) | 0.13 (0.10-0.17) |
| state push or pull | 0.24 (0.19-0.27) | 0.28 (0.23-0.31) | 0.28 (0.24-0.30) | 0.26 (0.24-0.54) |
| waiting on locks | 0.00 | 0.00 | 0.00 | 0.00 |
| other Python | 0.15 (0.12-0.20) | 0.20 (0.17-0.23) | 0.19 (0.16-0.23) | 0.19 (0.15-0.24) |

| Phase | resume | approve | submit | submit again | bounce |
|---|--:|--:|--:|--:|--:|
| load | 12-20 | 12-19 | 13-21 | 12-20 | 13-20 |
| **wall** | **5.72 (5.13-5.76)** | **4.32 (4.12-5.53)** | **6.73 (6.26-7.68)** | **7.01 (6.57-8.32)** | **4.86 (4.61-5.50)** |
| Python start, imports, exit | 2.86 (2.55-2.89) | 2.72 (2.65-3.72) | 3.05 (2.61-3.74) | 2.95 (2.82-3.55) | 2.86 (2.66-3.31) |
| config reads | 0.18 (0.16-0.20) | 0.18 (0.16-0.20) | 0.17 (0.16-0.21) | 0.18 (0.18-0.19) | 0.18 (0.16-0.19) |
| guards and fence reads | 0.66 (0.59-0.72) | 0.21 (0.19-0.23) | 0.45 (0.42-0.48) | 0.46 (0.42-0.66) | 0.21 (0.19-0.23) |
| bd calls | 1.30 (1.19-1.42) | 1.03 (0.94-1.26) | 1.93 (1.83-2.02) | 2.06 (1.95-2.57) | 1.47 (1.31-1.59) |
| git and provisioning | 0.12 (0.11-0.14) | 0.02 | 0.70 (0.67-0.76) | 0.70 (0.66-0.89) | 0.02 |
| state push or pull | 0.36 (0.34-0.39) | 0.00 | 0.22 (0.20-0.26) | 0.23 (0.20-0.26) | 0.00 |
| waiting on locks | 0.00 | 0.00 | 0.00 | 0.00 | 0.00 |
| other Python | 0.18 (0.17-0.19) | 0.16 (0.14-0.18) | 0.28 (0.26-0.30) | 0.29 (0.28-0.30) | 0.16 (0.14-0.19) |

At load 21 to 30 the wall medians were 0.1 to 0.8 s higher and the order of the phases did not
change (`results-highload.json`; `tables.py` prints both sets).

Process start is 0.04 s. The rest of the first row is import (2.3 to 2.7 s) and interpreter exit
(0.4 s). CPU time is 85 to 95 % of wall time.

Calls inside one command (medians): `config.load` 12 to 21 times, 7 to 18 HTTP calls to
`bd serve`, 3 to 9 `bd` processes, of which 1 to 4 read the writer fence with `bd sql`, and 5 to
15 git processes (70 in `submit`).

### Live read-only steps

Six runs each, load 13 to 26. `claim --help` 2.36 s (2.06-2.92), `claim --preview` 3.32 s
(2.97-4.88), `brief` 3.21 s (2.73-5.37). The write-verb host checks in process: 4.01 s
(3.70-4.10), of which the write guard 1.27 s (1.19-1.38; 0.35 s in the lab). Single commands,
load 11: `bd show` 0.23 s, `bd sql` on `bh_writer` 0.22 s, `bd gate list` 0.81 s
(0.75-0.86; lab 0.19 s).

The live cost of `config.load` is **not established**: 29 calls took 1.0 s in the probe, 47 took
1.7 s in one real submit, 59 took 0.16 s in another, and 17 to 26 took 0.1 to 0.25 s in the traced
commands. The two submit figures come from traces that are not on the branch. Nothing below counts
a saving for it.

### The pull and `bh-izfwlg`

`bh-izfwlg` skips the pull when this host is the only writer. It changes `claim`, `resume` and
`next`. In its place it reads the writer row (0.3 to 0.8 s), the HQ lease (1.5 to 2.5 s) and the
remote head (0.25 to 0.9 s), about 2 to 4 s together (`dev/alder`, on the bead). Measured there:
a re-claim went from **21.6 s to 10.2 s** (load 12.7 and 10.1, one run each; the second includes
`uv run` start-up). The bead landed after these measurements and was not measured again, so **treat
its figure as provisional**: a saving of about 10 to 12 s per claim and resume.

### Calls per week

| Verb | calls | clean durations | p25 | p50 | p75 | p90 | calls x p50, minutes |
|---|--:|--:|--:|--:|--:|--:|--:|
| claim | 190 | 49 | 27.6 | 31.1 | 36.4 | 41.8 | 98 |
| assign | 163 | 64 | 16.4 | 17.6 | 19.7 | 21.6 | 48 |
| resume | 74 | 57 | 23.7 | 25.2 | 27.1 | 30.9 | 31 |
| approve | 158 | 75 | 8.5 | 9.5 | 10.7 | 12.5 | 25 |
| bounce | 62 | 18 | 8.2 | 9.4 | 10.2 | 11.1 | 10 |
| submit | 208 | 84 | 25.2 | 34.0 | 180.3 | 181.5 | includes validation |

Limits: only Claude Code sessions on this host (no operator terminal, other harness, daemon or
`bh`'s own callers); a command that names a verb in quoted text is counted; a loop counts once;
durations include model-tool overhead and any wait under load; values near 180 s are a
foreground time limit, not a command's time.

### Total time per phase and week

Calls multiplied by the lab median (load 9 to 21), in minutes. This is the floor.

| Phase | assign | claim | resume | approve | submit | bounce | all |
|---|--:|--:|--:|--:|--:|--:|--:|
| Python start, imports, exit | 8.7 | 9.8 | 3.5 | 7.2 | 10.6 | 3.0 | **42.8** |
| config reads | 0.5 | 0.6 | 0.2 | 0.5 | 0.6 | 0.2 | 2.6 |
| guards and fence reads | 0.7 | 2.9 | 0.8 | 0.6 | 1.6 | 0.2 | 6.8 |
| bd calls | 1.5 | 3.0 | 1.6 | 2.7 | 6.7 | 1.5 | 17.1 |
| git and provisioning | 0.6 | 0.4 | 0.1 | 0.1 | 2.4 | 0.0 | 3.7 |
| state push or pull | 0.6 | 0.9 | 0.4 | 0.0 | 0.8 | 0.0 | 2.7 |
| waiting on locks | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 |
| other Python | 0.4 | 0.6 | 0.2 | 0.4 | 1.0 | 0.2 | 2.8 |
| **sum** | 13.1 | 18.3 | 7.0 | 11.4 | 23.6 | 5.1 | **78.5** |

These are lab minutes. On the factory the traced commands took 1.8 to 5.3 times as long, mostly
outside Python; Python time itself was 0.9 to 1.5 times the lab's. The weekly totals for
the removable parts are in the route comparison below.

### Import measurements

`imports.py`, data in `imports.json`: seven interleaved runs each, load 10 to 12.

| Variant | median s (min-max) |
|---|--:|
| `python -c pass` | 0.03 (0.03-0.04) |
| `import beadhive.cli` | 3.56 (3.30-4.66) |
| the same, then `os._exit` | 3.11 (2.81-4.41) |
| collector off, import | 3.14 (2.97-3.47) |
| collector off, import, `os._exit` | 2.75 (2.36-2.96) |

Both together save about 0.8 s **of an import**. No whole command was measured with them.
`-X importtime` shows 1,140 modules, 417 of them `beadhive` with 2.05 of 2.9 s, with bytecode
caches present.

### What removes each phase

| Phase | Would Rust remove it? | Would a Python change remove it? |
|---|---|---|
| Python start, imports, exit | Yes, once the whole command is native | Part: collector off and direct exit (0.8 s on an import); importing less, not prototyped |
| config reads | Mostly | Unknown; the live cost varies and is not explained |
| guards and fence reads, HQ lease reads | Only the Python part; the `bd`, git and secret processes remain unless replaced by native clients | Part, by reusing results inside one command; not measured |
| bd calls: ready probes | A port would not need to send them, but that is design, not language | **Yes**: share a session or drop the probe |
| bd calls: everything else | No: the time is in `bd`, `bd serve` and Dolt | Part: fewer calls; the API instead of `bd` processes (`bh-qdbqeg`), not measured |
| git and provisioning | No | Part: the container refresh repeats work; not measured |
| state pull | No | **Yes: `bh-izfwlg`** |
| state push | No | Already outside the verb |
| waiting on locks | No | No. None seen |
| other Python | Yes, once the whole command is native | Hardly |

### Three routes over the same six commands

The six are assign, claim, resume, approve, submit (without validation) and bounce: 855 calls a
week. **Counted in neither:** `check` (261), `merge` (150), `start` (52), `finish` (36),
`abandon`, `next` and every non-`work` command. Probe savings there would add to route C.

| Route | Saves, minutes a week | Confidence | What it takes |
|---|---|---|---|
| A. Rust port of all six | about 45 to 70 (Python runtime, 3.1 to 4.8 s a call at load 8 to 14); 48 on lab figures | Upper bound: assumes native start costs nothing; no prototype | Each command wholly native: guards, writer fence, HQ reads, claim records, provisioning, on paths where a mistake gives a double claim |
| B. Shared parts first (guards, fence, HQ reads in Rust) | about none until a whole command is native | The Python start stays | Reused by every later command, so it lowers the cost of A |
| C. Python fixes: pull | about 45 to 55 (264 calls, 10 to 12 s) | Provisional: one re-claim before and one after, load 12.7 and 10.1 | `bh-izfwlg`, landed, not measured again |
| C. Python fixes: ready probes | about 17 to 38 minutes a week expected, keeping one request a command (0.6 s each) | Request time measured; count depends on how many beads are molecule children | Small change in the beads client and one adapter |
| C. Python fixes: collector and exit | up to 11 (0.8 s a call) | Import only | Flush first, see below |
| C. total | about 60 to 105 | | |

A and C overlap only in the last row.

On route B: `bh-hoxky7` is building native read-only lookups, which is some of this groundwork.
It does **not** include the write guard or the fence, and a measurement on that bead today
(`dev/ferris`) found native lookups would be answered **0% of the time** on this host as things
stand, for several separate reasons. Nothing here counts it as paying off.

## Verdict: **NO-GO for filing a port build now (provisional)**

- The largest removable items in the traced commands are the pull on resume (14.6 of 29 s) and
  the unused ready probes on assign (6.0 s of 17 s at load 11, 8.8 s at load 37), and both have a
  Python fix. Python is not always smaller: on resume it was 4.8 s against 3.0 s of ready probes,
  and on approve, which pulls nothing, 3.1 s against 1.2 s.
- Over a week, Python runtime (45 to 70 minutes, an upper bound) is about the size of the pull
  saving (45 to 55 minutes).
- Python runtime is real and large: **3 to 6 s of every traced command**, at or above the lab's and
  growing with load. After the two fixes it would be about 30 to 50% of what is left
  (start, imports, exit, config and other Python: assign 3.5 of about 11 s, resume 4.8 of about
  14 s, approve 3.1 of about 6 s), and on
  some commands the largest single item. That is the case for Rust.
- What a port would actually save on the factory is **unknown**: no native command has been
  traced. One or two samples per command cannot settle shares, and `claim`, the most called
  command, has no trace.

So: fix first, trace again, and decide the port on a measured native prototype against the
fixed Python command. This verdict would change if that prototype saves most of the Python
runtime on a whole command.

## Recommendation

1. Now that `bh-izfwlg` has landed, trace a real claim and resume with `bhtrace.py`.
2. Stop the unused ready probes: one session per command and no separate probe session; then
   consider leaving the request out of per-command negotiation, with the fallback test above.
   This is the cheapest saving found: keeping one request a command, it is expected to save about
   17 to 38 minutes a week. The first part is `bh-yhopnq`.
3. If the collector and direct-exit change is tried: a direct exit skips the telemetry flush
   (`otel.py:615`), plugin process shutdown (`process_policy.py:291`), the publisher close
   (`activity_publisher.py:650`), a finalizer (`intake_beads.py:328`) and `logging.shutdown`.
   It must run all of them first, and be measured again on a whole command.
4. Trace more real commands as they happen: claim first, then enough of each to have a spread.
5. In `bh-moy9m0`, list what a native command needs and prototype `approve` (no pull, no
   provisioning; Python 2.7 of its 7.6 s), compared with the fixed Python.

## Appendix: the shell scripts

The scripts read `SPIKE_DIR` and `BH_SPIKE_*` variables for every host path. `lab.sh` needs a
namespace holder first: `unshare -rn sh -c 'ip link set lo up; echo $$ > netns.pid;
exec sleep 7200'`. The hive is a fresh `git init` with `bd init --server`, a bare git remote and a
`file://` Dolt remote, then `bh config init`, `addhive.py` and `bh host beads start`.

`env.sh`:

```sh
# disposable environment; source inside the netns
export L=${SPIKE_DIR:?}/lab
export HOME=$L/home BH_HOME=$L/home/.beadhive GIT_WORKSPACE=$L/ws BH_WORKTREES=$L/wt
export XDG_CONFIG_HOME=$HOME/.config XDG_CACHE_HOME=$HOME/.cache XDG_DATA_HOME=$HOME/.local/share XDG_STATE_HOME=$HOME/.local/state
export GIT_CONFIG_GLOBAL=$HOME/.gitconfig
export PATH=${BH_SPIKE_PATH:?directories with bh, bd and dolt}:/usr/bin:/bin
export BH=${BH_SPIKE_BH:?path of the installed bh}
export HIVE=$GIT_WORKSPACE/github/demo/lab
export BH_SKIP_SETUP_CHECK=1
export BH_WORKTREES_ALLOW_TMPFS=1
```

`lab.sh`:

```sh
#!/bin/bash
# run a command in the disposable env, inside the persistent loopback-only network namespace
J=${SPIKE_DIR:?scratch directory holding these scripts}
exec env -i TERM=dumb LANG=C.UTF-8 USER="$USER" nsenter -t "$(cat $J/netns.pid)" -U -n --preserve-credentials bash --norc --noprofile -c '. '$J'/env.sh; cd "$HIVE" 2>/dev/null || cd '$J'; "$@"' bash "$@"
```

`rep.sh`:

```sh
# one repetition of every verb on fresh beads; run through lab.sh
R="python3 -I $J/run.py"
J=${SPIKE_DIR:?scratch directory holding these scripts}
R="python3 -I $J/run.py"
cd $HIVE
mk() { bd create "bench $1 $2" -t task -p 2 2>&1 | grep -o 'lb-[a-z0-9.]*' | head -1; }
A=$(mk a $1); B=$(mk b $1)
$R assign -- $BH work assign $A --to dev/lab --as disp/lab
$R claim_after_assign -- $BH work claim $A --as dev/lab
$R claim_repeat -- $BH work claim $A --as dev/lab
$R claim_fresh -- $BH work claim $B --as dev/lab
WT=$($BH worktree path --bead $A 2>/dev/null | tail -1)
(cd "$WT" && echo "$1" > f-$A.txt && git add -A && git commit -qm "feat(lab): add $A")
$R submit -- $BH work submit $A --as dev/lab
$R bounce -- $BH work bounce $A -m "please adjust" --as disp/lab
$R resume -- $BH work resume $A --as dev/lab
(cd "$WT" && echo "again $1" >> f-$A.txt && git commit -qam "fix(lab): adjust $A")
$R submit_again -- $BH work submit $A --as dev/lab
$R approve -- $BH work approve $A --as disp/rev
```

`live.sh`:

```sh
J=${SPIKE_DIR:?scratch directory holding these scripts}
cd "${BH_SPIKE_REPO:?a checkout of the live hive}"
BH=${BH_SPIKE_BH:?path of the installed bh}
R="python3 -I $J/run.py"
PY=${BH_SPIKE_PYTHON:?the installed release python}
$R live_guard_probe -- $PY $J/guardprobe.py
$R live_claim_preview -- $BH work claim bh-fs1xmp --as dev/juno --preview
$R live_brief -- $BH work brief bh-fs1xmp
$R live_help -- $BH work claim --help
```
