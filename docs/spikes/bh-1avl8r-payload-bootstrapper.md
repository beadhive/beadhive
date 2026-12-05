# Spike `bh-1avl8r` — PyApp or a small custom uv bootstrapper for the shim's pinned Python payload?

**Bead:** `bh-1avl8r` · **Seat:** `dev/rust-boot` · **Type:** research-only (prototype code only
under `docs/spikes/scripts/bh-1avl8r/`; no product code)
**Feeds decision on:** `bh-4ac0he` (GO/NO-GO on the Rust front end, M0 criteria G1, G2, G4, G6);
the ADR `docs/design/rust-front-end-python-payload-adr.md`, Decisions 2, 4 and 6.

## Question

For the Rust front end's exact-version Python payload, which installer/launcher should the shim
use: **PyApp** (a planner suggestion, unverified until now) or a **minimal custom Rust
bootstrapper on uv**? Both must install exactly `beadhive==0.42.5` into their own environment on
first run, write and check a version stamp, and forward argv, exit code, signals, stdin and the
TTY. Measured against GO criteria G1 (warm overhead), G2 (fidelity, including hooks and bh-mcp
stdio), G4 (offline install with the payload embedded) and G6 (nothing forecloses Windows).

Not asked: Rust versus Go (Decision 1), whether native commands should exist (Decisions 3 to 5),
or the release pipeline (G3, G5).

## Method

Everything is reproducible from `docs/spikes/scripts/bh-1avl8r/`. All binaries, wheels and
`target/` stay under that directory and are gitignored; only sources are committed.

- **Payload and baseline.** The wheel is built from this checkout (`uv build --wheel`, version
  **0.42.5**), its dependencies downloaded into a local wheelhouse (75 files, 23 MB), and the
  payload runs on uv-managed CPython 3.12.13. "Direct" means the payload's own
  `…/bin/bh` console script in the custom prototype's environment. At 0.42.5 a bare
  `bh --version` costs about **112 ms** and `bh --help` about **4.2 s** (before the lazy-import
  work in `bh-bpi6ws`, which will shrink the second). G1 is overhead *over the payload*, so the
  absolute shim-added milliseconds below do not change when the payload gets faster.
- **Custom prototype** (`shim/*.md`, the Cargo project stored with an `.md` suffix because the
  native impact map owns only `.py`, `.md` and `.json`; `materialize_shim.py` rebuilds it under
  `work/shim/`; 313 lines of Rust plus a 44-line `build.rs`; dependencies `sha2`,
  `flate2`, `tar`, and `libc` only under `cfg(unix)`). `build.rs` embeds the package version and
  the wire release `latest` (**2.38.0**) from `docs/schemas/wire/index.json`, collects the
  deprecated releases, and refuses to build if `latest` is deprecated. First run: `uv venv` then
  `uv pip install beadhive==0.42.5` into `<payload root>/<package version>/`, ask the payload for
  its version, write `.bh-stamp` (`package`, `wire`, `hash` = sha256 of the dist-info `RECORD`).
  Warm path: read the stamp, compare package and wire with the embedded values, `exec` the
  console script (Unix default) or spawn-and-wait (`BHSHIM_SPAWN=1`, the path Windows would use,
  with `sigaction` forwarding of INT/TERM/HUP/QUIT and re-raising the child's fatal signal). The
  binary dispatches on `argv[0]` (`bh`, `bh-mcp`, …). Offline: `BHSHIM_BUNDLE` embeds a tar.gz
  holding `uv`, a standalone CPython and the wheelhouse, and the install runs `--offline
  --no-index`. A host-only test seam, `BHSHIM_PAYLOAD_ROOT`, keeps runs away from the real
  `$BH_HOME` (the payload also reads `BH_HOME`); it is not a proposed surface.
- **PyApp 0.31.0** (crate from crates.io, **Apache-2.0 OR MIT**, published 2026-10-27, the
  latest on crates.io today), built unmodified with `cargo build --release -j 4`. Online variant:
  `PYAPP_PROJECT_NAME/VERSION`, `PYAPP_UV_ENABLED=1`, `PYAPP_PYTHON_VERSION=3.12`,
  `PYAPP_EXEC_SPEC=beadhive.bootstrap.cli:main` (a second build with `…mcp:main` for `bh-mcp`).
  Offline variant: `PYAPP_DISTRIBUTION_PATH` (CPython plus every dependency pre-installed, since
  PyApp's embedding holds a distribution and the project wheel but not a wheelhouse),
  `PYAPP_PROJECT_PATH` (the embedded `beadhive` wheel), `PYAPP_FULL_ISOLATION=1`,
  `PYAPP_PIP_EXTRA_ARGS=--no-index`.
- **Harnesses.** `bench.py` interleaves candidates round by round and reports p50/p95 of
  wall-clock (`subprocess.run`, stdin `/dev/null`, output captured); `fidelity.py` runs the same
  invocations against each candidate and diffs every observation against the direct payload;
  `lifecycle.py` and `pyapp_lifecycle.py` cover refusal, upgrade and rollback. Offline runs use
  `unshare -rn` (a network namespace with no routes) and a fresh cache directory.
- **Host.** Shared factory host, 32 CPUs. `uptime` at the start of each benchmark: load average
  about 2.7 to 4.3 (never idle), so the p95 columns carry host noise; p50 and the no-op payload
  run are the reliable ones. This is not the isolated quiet-host perf suite named in G1.

## Evidence

### 1. G1, warm overhead over the payload (n = 300 to 1000, interleaved)

| Run | Candidate | p50 ms | p95 ms | Added p50 | Added p95 |
|---|---|---|---|---|---|
| `bh --version`, run 1 (load 4.3) | direct payload | 110.9 | 152.6 | | |
| | custom, exec | 112.6 | 167.2 | **+1.7** | +14.6 (noise) |
| | custom, spawn | 114.5 | 168.5 | **+3.6** | +15.9 (noise) |
| | PyApp | 112.4 | 166.1 | **+1.5** | +13.5 (noise) |
| `bh --version`, run 2 (load 2.7) | direct payload | 112.1 | 163.4 | | |
| | custom, exec | 112.5 | 167.0 | **+0.5** | +3.6 |
| | PyApp | 112.4 | 167.7 | **+0.3** | +4.3 |
| `bh --help`, n = 40 (load 1.9) | direct payload | 4203.8 | 4620.9 | | |
| | custom, exec / spawn | 4207.5 / 4186.6 | 4586.8 / 4912.2 | +3.8 / lost in noise | lost in noise |
| | PyApp | 4239.7 | 4744.4 | +36 (noise-bound) | |
| Shim alone: `/bin/true` as the payload, n = 1000 | direct `/bin/true` | 2.6 | 3.0 | | |
| | custom, exec | 4.0 | 4.8 | **+1.4** | +1.7 |
| | custom, spawn | 4.8 | 5.5 | **+2.3** | +2.5 |

The shim's own cost is **about 1.4 ms (exec) and 2.3 ms (spawn)** per call, a stat-and-read of a
small stamp file and one `exec`. PyApp is in the same band (its warm path is a directory-exists
check, then `python -I -c <entry>`). Both sit one order of magnitude under the ~20 ms ceiling.

### 2. First-run install time (online, cold caches; `--version` including the install)

| | Custom (uv) | PyApp |
|---|---|---|
| Cold: no uv cache, no managed CPython | **5.6 s** | **4.8 to 5.1 s** (downloads the PBS distribution, uv, then the wheels) |
| uv cache and CPython warm (new environment) | **0.7 to 0.9 s** | **0.7 s** (the 0.42.4 build) |
| Offline, embedded payload, cold | **3.7 s** (unpack bundle, venv, install from wheelhouse) | **8.4 s** (unpack distribution, then pip) |

The custom number assumes `uv` is already on `PATH` (`BH_UV` overrides); acquiring uv is
unsolved, see Open questions. PyApp downloads uv itself when `PYAPP_UV_ENABLED` is set.

### 3. G2, fidelity against the direct payload (`fidelity.py`)

Observations compared: `bh --version`, an unknown command and an unknown flag (exit 2 plus usage
text), `bh --help` (piped), `bh hive context --hook-json` outside a hive, the real plugin hook
scripts `bh-preflight.sh` and `hive-context.sh` (the SessionStart pair, with the candidate first
on `PATH`), an empty stdin, a full MCP session over stdio (`initialize`, `tools/list`, close by
EOF, then by SIGTERM), `bh --help` and `--version` on a pty, and INT/TERM sent to a running
`bh hive context` (about 3 s of imports) by `kill`, by `killpg`, and by typing Ctrl-C on a pty.

| Observation | Custom, exec | Custom, spawn | PyApp |
|---|---|---|---|
| exit codes (0, 2, hooks 0) | same | same | same |
| stdout and stderr bytes | same | same | **differ: program name is `-c`** (`Usage: -c [OPTIONS]…`) |
| MCP initialize, `tools/list` (10 tools), EOF exit | same | same | same |
| SIGTERM to bh-mcp (`-15`) and to `bh hive context` by pid or group | same | same | same |
| SIGINT by pid, by group, by pty Ctrl-C (`-2`) | same | same | same |
| TTY: rich output on a pty | byte-identical | byte-identical | 11 more bytes (the `-c` name) |
| Hooks (`bh-preflight.sh`, `hive-context.sh`) | same | same | same |

Spawn mode forwards a signal only when it was sent by `kill(2)` (`si_code == SI_USER`); a
terminal-generated Ctrl-C already reaches the child through its process group (`SI_KERNEL`) and
forwarding it again would double-deliver. After the child dies from a signal the shim re-raises
it with the default disposition, so the parent shell sees the same status.

Caveats: the hook scripts print nothing in this environment (no zero-footprint hive context), so
their equality is about exit status and silence, not injected JSON; a bh-mcp server that is idle
on stdin **ignores SIGINT in every candidate including the direct payload** (a payload
behaviour, not the shim's); PyApp's prog name is a defect of running `python -c` and might be
fixable with a custom `PYAPP_EXEC_CODE` that sets `sys.argv[0]` (not tried). PyApp also injects
`PYAPP=1`, runs Python with `-I`, and reserves a top-level `self` command group (documented).

### 4. G4, offline install with the embedded payload (no network namespace)

- **Custom:** one **83.5 MB** binary embeds uv (63.7 MB, the host's build), CPython 3.12.13 and
  the wheelhouse; first run unpacks to `payload/runtime-<ver>/` (199 MB on disk) and builds the
  92 MB environment from the wheelhouse with `--offline --no-index`. Works with no route out.
- **PyApp:** one **60.8 MB** binary embeds the distribution and the wheel; first run unpacks and
  installs in 8.4 s, no network. It required two non-default pieces: dependencies baked into the
  embedded distribution (embedding takes no wheelhouse), and `PYAPP_FULL_ISOLATION=1` (without
  it PyApp creates a fresh venv that does not see the distribution's site-packages and pip fails
  looking for `attrs`). uv-managed CPythons carry a PEP 668 marker that blocks pip, so the
  stand-in had to remove it. PyApp's own uv is downloaded at runtime, so offline means pip.

### 5. Binary size

| Binary | Size |
|---|---|
| Custom, online | **369 KB** (`opt-level=z`, LTO, stripped) |
| Custom, offline | 83.5 MB |
| PyApp 0.31.0, online | 4.0 MB |
| PyApp, offline | 60.8 MB |

Build cost: PyApp 2 min 19 s cold at `-j 4` plus
30 to 40 s per variant; custom 17 s cold at `-j 2`. No sccache on this host.

### 6. Version stamp, refusal, upgrade and rollback (`lifecycle.py`, `pyapp_lifecycle.py`)

Custom shim (exit codes are placeholders for the M1 numbers):

| Scenario | Result |
|---|---|
| warm run | rc 0, 113 ms |
| stamp says package 0.42.4 | **rc 70**, names both versions and the repair, 3 ms |
| stamp says wire 2.37.0 | **rc 71**, 3 ms |
| stamp says wire 1.4.0 (deprecated in the embedded index) | **rc 72**, 3 ms |
| stamp unreadable, payload intact | rewritten from the payload's own answer, rc 0 |
| no stamp and payload uninstalled | **rc 73** (cannot verify, refuses) |
| no stamp and the payload is 0.42.4 | **rc 70** (asks the payload, refuses) |
| interrupted install (marker, no stamp) | wiped and reinstalled, rc 0 |
| hash field tampered | **not detected** on the warm path (by design: cost) |
| upgrade, 0.42.4 shim | new `payload/0.42.4/` beside the old one, first run 0.75 s |
| rollback, 0.42.5 shim again | warm, no reinstall (both dirs kept) |

PyApp (install dir is `<platform data dir>/pyapp/beadhive/<dist id>/<version>`):

| Scenario | Result |
|---|---|
| swap the payload to 0.42.4 under the 0.42.5 binary | **runs 0.42.4, no refusal** (rc 0) |
| uninstall `beadhive` from its environment | rc 1, raw `ModuleNotFoundError` |
| upgrade (0.42.4 build) and rollback (0.42.5 build) | side by side, both warm; repair with `self restore` (0.42 s) |

PyApp has **no stamp and no check beyond "install directory exists"**, and no wire-release
concept, so Decision 6's lockstep refusal cannot be expressed in it.

### 7. G6, Windows

- **Custom:** `cargo check --release --target x86_64-pc-windows-msvc` passes (the dependency tree
  has no Unix-only crate; `libc` is `cfg(unix)`). Against Decision 2: (1) spawn-and-wait exists
  and is the only path on Windows, signals sit behind `cfg(unix)` and the mapping to console
  control events and a job object is **unwritten**; (2) paths go through one layer but the
  prototype joins `HOME`/`USERPROFILE` by hand (a platform-directories crate is still needed);
  (4) uv is called directly, no `sh -c`; (5) the target builds; (6) clean. Nothing here
  forecloses Windows; the console-event mapping is work, not a blocker.
- **PyApp:** is a Windows-capable launcher (spawn-and-wait via `status()` on Windows, `pythonw`
  for GUIs) but **fails Decision 2 item 2**: its install root comes from the `directories` crate
  (`ProjectDirs("", "", "pyapp")`), overridable only by an environment variable the *caller*
  must set (`PYAPP_INSTALL_DIR_BEADHIVE`). It cannot place the payload under
  `$BH_HOME/payload/<version>/` as the `~/.beadhive/` layout contract wants without a wrapper.
  Not tried on Windows.

## Verdict — **GO for the custom uv bootstrapper; NO-GO for PyApp as the shim's payload layer**

| Criterion | Custom on uv | PyApp 0.31.0 |
|---|---|---|
| **G1** warm overhead ≤ ~20 ms | **GO**, +0.5 to +3.6 ms p50 (+1.4 exec, +2.3 spawn alone) | passes, +0.3 to +1.5 ms p50 |
| **G2** exit codes, signals, stdin, TTY, hooks, bh-mcp | **GO**, identical in exec and spawn | fails strictly (prog name `-c`; otherwise identical) |
| **G4** offline, embedded payload | **GO**, 83.5 MB, 3.7 s | passes with caveats, 60.8 MB, 8.4 s |
| **G6** Windows not foreclosed | **GO**, cross-check passes, signal mapping unwritten | native Windows, but violates Decision 2 item 2 |
| Decision 6 stamp, lockstep, four refusals | built and exercised (70 to 73) | **cannot be expressed** |
| Decision 4 recognise-or-delegate | the shim is the front end | PyApp is an application, not a library: it would be a child of the shim |

What decides it is not speed (a tie) but ownership. The Rust front end must itself answer
`--version`, recognise operations and *refuse a mismatched payload before running it*; PyApp
runs whatever sits in its install directory and cannot be made to check anything. Using it
would mean a Rust shim that execs a PyApp binary that execs Python: two launchers, two install
layouts, and the shim still writing its own stamp. The custom prototype is 313 lines.

## Recommendation

1. **Adopt the custom bootstrapper on uv** for M1 (as the module inside the shim crate, not a
   separate binary), with `exec` by default on Unix and the spawn-and-wait path built and tested
   in CI from day one, since Windows would use it. Keep PyApp as a fallback comparison only; its
   MIT/Apache licence is not the obstacle.
2. M1 should carry forward these prototype decisions: payload dirs keyed by package version
   (side-by-side upgrade, instant rollback); an `.installing` marker so an interrupted install
   rebuilds; build the environment in place (console-script shebangs hold absolute paths, a
   rename-into-place breaks them); the first run and any unstamped run ask the payload and refuse
   on doubt; forward only `kill(2)` signals and re-raise a fatal child signal.
3. **Close the wire-release gap first** (ADR, "Gap M1 must close"). Today the shim *cannot* ask
   the payload for its wire release, so the stamp's `wire` is the embedded value and refusal 2
   is only a stamp comparison, not an independent check. Without a payload-reported wire release
   the lockstep check is half-evidence.
4. For offline, ship the bundle as a separate, optional artifact first (the 83.5 MB binary is
   dominated by uv at 63.7 MB plus CPython); evaluate zstd, a stripped upstream uv and a trimmed
   CPython before committing to a single fat binary.

### Open questions (not settled by this spike)

- **Acquiring uv online.** The prototype needs `uv` on `PATH`. Options: embed a pinned uv
  (adds ~35 to 64 MB, defeats the 369 KB online binary), download a hash-pinned release at first
  run, or depend on the installer. A decision for the release spike.
- **Concurrent first runs.** The prototype builds in place with no lock; two simultaneous first
  runs (a hook plus a session) can race. Needs a lock file (PyApp locks on a shared resource).
- **Warm-path integrity.** The `hash` is written but never re-read on the warm path; a tampered
  environment with a valid stamp passes. Whether to pay a `RECORD` hash per run (~10 ms) or only
  after the stamp's mtime changes is a policy call.
- **Windows signal mapping** (console control events, job object), and the platform-directories
  crate choice; both M-Windows work under `bh-0mq18t`.
- **Measured on a loaded host.** G1 should be re-run in the isolated quiet-host perf suite; the
  shim-alone figures (1.4 and 2.3 ms) suggest it will pass by a wide margin.
- **Hook output.** The SessionStart scripts printed nothing here; a run inside a zero-footprint
  hive would add JSON equality to G2.
