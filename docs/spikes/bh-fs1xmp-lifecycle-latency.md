# Spike `bh-fs1xmp`: where the time goes in claim, assign, resume and approve

**Bead:** `bh-fs1xmp`, **Seat:** `dev/juno`, **Epic:** `bh-pzfw1w`, **Type:** measurement only
**Feeds:** `bh-moy9m0` and the decision `bh-vxez4h`

## Question

How much of `bh work claim`, `assign`, `resume` and `approve` (and of `submit` and `bounce`
without their validation) goes to Python start and imports, config and HQ reads, guards and
fence reads, bd calls, git and provisioning, state push or pull, and lock waits? Is a port of a
lifecycle command to Rust worth it, compared with the cheapest Python change?

## Method

All on the factory host (32 CPUs), 2026-12-25, installed `bh` 0.54.13 (Python 3.12), `bd` 1.4.0,
`dolt` 2.7.7. Evidence and scripts are in [artifacts/bh-fs1xmp/](artifacts/bh-fs1xmp/). The scripts keep the session's scratch paths; edit them to run elsewhere. `rep.sh` takes a repetition number; `rep*.log` and the per-run lab hive were not kept.

1. **Phase tracer** (`sitecustomize.py` through `PYTHONPATH`, `run.py`). One `bh` process records
   intervals for imports, child processes, HTTP calls to `bd serve`, direct SQL, `config.load`,
   the write guard, `worktree.ensure`, the state hand-off and `flock`. Each instant goes to one
   phase: import first, then lock, guard, state push or pull, else the innermost interval; time
   covered by nothing is "other Python". Start is command launch to tracer load, exit is
   `atexit` to process end. Six alternating runs of `claim --help` showed no overhead beyond
   noise.
2. **Disposable hive** (`env.sh`, `lab.sh`, `addhive.py`, `rep.sh`). Own `HOME`, `BH_HOME`,
   server-mode store, `bd serve`, `file://` git and Dolt remotes, inside a network namespace
   with loopback only, so it has no route to the live HQ. `single_pusher` is on, as the live
   push log shows the factory runs. `validate_cmd` is `true`. Six repetitions of every verb, one
   at a time, run twice (load 9 to 21, and 21 to 30).
3. **Live hive, read-only** (`live.sh`, `guardprobe.py`, `bdlive.py`), six runs each:
   `claim --preview`, `brief`, `--help`, single read-only `bd` commands, and the host checks of a
   write verb called in process (`guard_capability`, `locate`, `bd show`). Those checks fetch
   from the HQ remote, as every write verb does; nothing was written to the hive.
4. **Calls per week** (`calls.py`): `bh work <verb>` in Bash tool calls of the Claude Code
   transcripts changed in the last 7 days (510 files), without `--help` and `--preview`.
   Durations come from calls that ran one verb in the foreground with no loop or build in the
   same command. Only names, counts and durations were kept.

### What the disposable hive does not have

Read the lab figures as a **floor**, not as factory times. It has: no HQ and no writer-fence
cutover (so the write guard is nearly free); a tiny store; a local remote (pull 0.3 s); no
parent molecule; a repository of one file with no `uv sync` or `just setup`; storage on tmpfs; a
user namespace where the caller is uid 0; and `BH_SKIP_SETUP_CHECK=1` and
`BH_WORKTREES_ALLOW_TMPFS=1` set.

## Evidence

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
change (`results-highload.jsonl`; `tables.py` prints both sets).

Process start is 0.04 s. The rest of the first row is import (2.3 to 2.7 s) and interpreter exit
(0.4 s). CPU time is 85 to 95 % of wall time.

Calls inside one command (medians): `config.load` 12 to 21 times, 7 to 18 HTTP calls to
`bd serve`, 3 to 9 `bd` processes, of which 1 to 4 read the writer fence with `bd sql`, and 5 to
15 git processes (70 in `submit`).

### Live hive, read-only

Six runs each, load 14 to 26.

| Read-only step | wall | imports and start | guard | other |
|---|--:|--:|--:|--:|
| `claim --help` | 2.36 (2.06-2.92) | 2.23 | - | 0.13 |
| `claim --preview` | 3.32 (2.97-4.88) | 2.72 | - | 0.60 |
| `brief` | 3.21 (2.73-5.37) | 2.62 | - | 0.59 |
| write-verb host checks, in process | 6.41 (5.81-8.91) | 2.21 | **3.67 (3.33-4.07)** | 0.53 |

The write guard costs 3.7 s on the factory against 0.35 s for the same check in the lab. Inside one typical run: 22
`config.load` calls 0.8 s, `git fetch` 0.4 s and `git ls-remote` 0.35 s, 24 `fnox` secret
lookups 0.4 s, 80 SQL queries over 12 connections 0.2 s, 15 `ssh-keygen` checks 0.14 s, and
about 1 s of other work in Python. Some of the `config.load` calls belong to `locate`.

Single commands on the live store, six runs each, load 11: `bd show` 0.23 s (0.22-0.26),
`bd sql` on `bh_writer` 0.22 s, `bd gate list` **0.81 s** (0.75-0.86; lab 0.19 s),
`bd list --status in_progress` 0.79 s, `bd --version` 0.11 s. Adding a worktree of this
repository (shallow clone on tmpfs) took 0.56 s (0.52-0.73), load 10.

The pull on claim could not be timed here: it writes the local store. Single readings: 8.6 s
(`bh-ez4hp4`, 2026-12-01) and 14 s (claim trace, 2026-12-25); `dev/alder` reports about 14 s on
`bh-izfwlg`. The state push no longer runs inside a verb on this hive: the host pusher publishes
it, in 17 to 38 s for the last eight pushes in its log.

### With and without `bh-izfwlg`

`bh-izfwlg` skips the pull when this host is the only writer, and reads the HQ lease instead
(1.5 to 2.5 s, `dev/alder`'s reading on the bead). It changes only `claim`, `resume` and `next`.
The figures below are assembled, not measured: lab wall, plus 3.3 s of guard on claim (not seen
on resume), plus 0.6 s of live `bd gate list`, plus the live pull or lease read.

| Command | lab, with its 0.3 s pull | lab, pull removed | factory without (estimate) | factory with (estimate) | observed p50, 7 days |
|---|--:|--:|--:|--:|--:|
| claim | 5.75 | 5.47 | about 23 | about 11 | 31.1 |
| resume | 5.72 | 5.36 | about 20 | about 8 | 25.2 |
| assign | 4.82 | unchanged | about 9 | unchanged | 17.6 |
| approve | 4.32 | unchanged | about 5 | unchanged | 9.5 |

The claim estimate matches the one traced claim (22 s). All four are **below the observed
medians**, by 4 to 9 s. Candidates, none measured here: real provisioning (`uv sync`,
`just setup`), the refresh of a parent molecule, waits on other processes, and heavier load than
during these runs. No lock wait appeared in any run, but nothing competed for the lab's locks.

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

On the factory, add about: pull on claim and resume 62 minutes (about 9 once `bh-izfwlg` swaps
it for the lease read), live guard on assign, claim and submit 31 minutes, live `bd gate list` 9
minutes. The pull and the guard figures rest on one and six readings.

### Import measurements

`import beadhive.cli` alone, 7 runs, load 10 to 13: 3.42 s (3.22-3.58); bare `python -c pass`
0.03 s. `-X importtime` shows 1,140 modules, 417 of them `beadhive` with 2.05 of 2.9 s. Bytecode
caches are present, so this is module execution (CLI registration, model building), not
compilation. With the collector off and `os._exit` after import: **2.67 s** (2.49-3.44), 0.75 s
less.

### What removes each phase

| Phase | Would Rust remove it? | Would a Python change remove it? |
|---|---|---|
| Python start, imports, exit | Yes, only when the whole command is native; a partial port keeps all of it | Part. Collector off during import and a direct exit: 0.75 s measured. Import only what the verb needs: likely the larger gain, **not prototyped**. A resident process would remove most, not measured |
| config reads | Mostly (faster parse, one read); native config reads are tracked in `bh-kynhns`, `bh-xjwx0g` | Mostly: load once per command (0.2 s lab, up to 0.8 s in the live guard) |
| guards and fence reads | No for the I/O (git, `fnox`, SQL, `bd sql`); only the Python part, about 1 s | Part: reuse one config, one SQL connection and each secret; the two git reads of the remote check freshness and need care |
| bd calls | No: the time is in `bd` and `bd serve` | Part: the API session instead of `bd` processes (`bh-qdbqeg`) |
| git and provisioning | No | No, apart from fewer git processes in `submit` |
| state push or pull | No | Pull: **yes, `bh-izfwlg`**. Push: already out of the verb |
| waiting on locks | No | No. None seen |
| other Python | Yes, when the whole command is native | Hardly (0.2 to 0.3 s) |

## Verdict: **NO-GO** for porting a lifecycle command to Rust now

A fully native command would save the Python runtime: about 3 to 3.5 s a call in the lab (start,
imports, exit, config, other Python), plus about 1 s of Python inside the live guard. For claim,
assign, resume and approve (585 calls a week) that is about 35 to 45 minutes a week. The price is
a port of the guards, the writer fence, HQ reads, claim records and worktree provisioning before
the first command saves anything, on the paths where a mistake gives a double claim or an
accepted write that should be refused.

`bh-izfwlg`, a Python change already being built, saves about 12 s on each claim and resume
where it applies, about 50 minutes a week. After it, the live time that is left is mostly guard
I/O, bd calls, git and work not yet explained; a Rust front end removes none of the first three.

The figure that would change this verdict is a measured native prototype against a Python command
with trimmed imports. This spike measured neither, and the 4 to 9 s gap between estimate and
observed medians means the factory shares are weak.

## Recommendation

1. Land `bh-izfwlg`, then measure claim and resume on the factory again.
2. Cut the Python time in place, in this order: collector off during import and a direct exit
   after flushing (measured 0.75 s, every command); import only what the verb needs; in the write
   guard, load config once, reuse the SQL connection and secrets.
3. Serve `bd gate list` from the API session or cache it in the command (0.8 s live).
4. Trace one real claim and assign on the factory with provisioning, to explain the gap before
   any port is costed.
5. Keep `bh-moy9m0` to the dependency list and compare any prototype with step 2, not with
   today's Python. If one command is prototyped, take `approve`: no pull, no provisioning, no
   write guard seen in its trace, and Python is 2.7 of its 4.3 s. It saves little in total
   (about 7 minutes a week).
