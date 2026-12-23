# Spike `bh-b7lqh1` — can server_store's Dolt fixtures run in testcontainers (bd external mode)?

**Bead:** `bh-b7lqh1` · **Seat:** `dev/tc` · **Type:** research-only (no product code)
**Feeds decision on:** the decision bead of epic `bh-ozhgz0` (retire the home-grown isolation
fence), seeded by `bh-6kgf7j` direction B

## Question

Can the stores `tests/harness/server_store.py` builds (one `dolt sql-server` per store, copied
from a sealed template) run instead against a `dolt sql-server` in a testcontainers container,
with `bd` pointed at it in external-server mode, so that:

- (a) a run killed with `SIGKILL` leaves no Dolt tree and no server process on the host;
- (b) wall time and peak memory are no worse than today for a fixed sample of Dolt-backed tests;
- (c) it works on the factory (Docker 29.7.1) and on GitHub-hosted ubuntu runners?

Not asked: retiring the fence, porting every test, or changing product code. The prototype is
test-only and opt-in (`docs/spikes/artifacts/bh-b7lqh1/`).

## Method

1. **Which tests.** Read the stateful recipe (`justfile:949-953`: `-m "not integration and not
   pants_profile"`) and grepped every test module for `harness.server_store`, `bd init --server`,
   `sql-server` and the `dolt_server` marker, then checked each hit's `pytestmark`.
2. **bd external mode by hand.** Against `dolthub/dolt-sql-server:2.7.7` (same Dolt as the host,
   2.7.7) with `bd 1.4.0`: `bd init --server --external --server-host 127.0.0.1 --server-port P`,
   then `bd create` / `bd list` / `bd dolt status` / `bd dolt start`, and the metadata it writes.
   Database copy inside one server: `cp -r` of a database directory, and
   `CALL DOLT_BACKUP('sync-url' | 'restore', ...)`.
3. **Prototype** `tc_dolt_plugin.py` (opt-in pytest plugin, `-p tc_dolt_plugin`, gated by
   `BH_TEST_DOLT_CONTAINERS=per-worker|per-store`). It monkeypatches `harness.server_store`
   (`init_server`, `seal`, `acquire`, `server_port`, `stop_server`, `ServerStore.start`) at
   session start, and `harness.hive._clone_beads_template` for the server-mode hive path
   (Evidence 13); the test modules are unchanged. testcontainers-python 4.15.0 was installed
   with `uv pip install --target <scratch> --no-deps` (its runtime deps `docker`, `wrapt`,
   `python-dotenv` are already in the project venv) and put on `PYTHONPATH`; no project
   dependency file changed. Ryuk is testcontainers' default (`testcontainers/ryuk:0.8.1`,
   `RYUK_RECONNECTION_TIMEOUT=10s`).
4. **Measurement** `measure.py` runs one command in its own session with a private `TMPDIR` under
   `/tmp` (tmpfs on the factory, so the number is what the run costs in RAM there) and a run
   marker in its environment. Every 0.5 s it sums RSS and PSS (`/proc/<pid>/smaps_rollup`) over
   the run's descendants plus every process carrying the marker (detached `dolt sql-server`,
   `bd serve`, `bd db-proxy-child`), and `memory.current` of every testcontainers container's
   cgroup. Peak = max over samples of host RSS + container memory. After exit it records `du` of
   the private `TMPDIR`, surviving marker processes and surviving containers. A kill run sends
   `SIGKILL` to the run's whole process group (pytest and its xdist workers) either 50 s in or the
   moment a `bd db-proxy-child` exists, then waits for Ryuk and lists survivors again. (Its third
   trigger, `--kill-after-servers N`, first counted Dolt containers as "all testcontainers
   containers minus one", wrong with one Ryuk per worker; it now counts the containers carrying
   the plugin's own `bh-spike` label, and the JSON gains `peak.dolt_containers`. No reported run
   used that trigger.)
5. **The fixed sample**, the same in every configuration, `-n 4 -m integration`, 82 tests:
   `tests/test_intake_hold_int.py`, `test_intake_link_int.py`, `test_intake_milestones_int.py`,
   `test_intake_dimension_reset_int.py`, `test_intake_bead_store_int.py`,
   `test_store_target_scoping_int.py`, `test_backfill_bd_int.py`, `test_work_readiness_int.py`.
   Together they use every `server_store` path: template build and copy, the harness's own
   `bd` calls (`own_store_env`), product `bd` calls with the test's environment
   (`pin_ambient_port`), and `bd serve` with its `bd db-proxy-child` (the intake API store).
6. **Configurations:** `base-unfenced` (today's harness, plain `uv run pytest`), `base-fenced`
   (the same under `./scripts/isolate --profile gate`, as the gate runs it), `tc-per-worker`,
   `tc-per-store`. Runs were strictly one at a time; `free -g` showed at least 29 GB available
   before each.
7. **GHA.** `gha-tc-probe.yaml` and a shell driver ran the same configurations on
   `ubuntu-24.04` through throwaway wrapper commits pushed to
   `refs/heads/bh/validate/spike-b7lqh1-*` (each commit added the workflow and dropped
   `validate.yml`, which would otherwise fail for want of a request file). Each ref was deleted
   after its run was read (Evidence 10). The committed driver, `gha_run.py`, is a
   Python port of that shell script (the hive's native impact map owns no `.sh` under
   `docs/spikes/artifacts`); the port itself was not re-run on GHA. Both runs' `measure.py`
   JSONs are committed: `results/gha-run1/` (run 51136257569, 7 files) and `results/gha-run2/`
   (run 51140382793, 4 files), under `docs/spikes/artifacts/bh-b7lqh1/`.
8. **No Docker / no testcontainers:** the first sample file with `DOCKER_HOST` pointing at a
   missing socket, and with testcontainers off `PYTHONPATH` (factory; see Evidence 11 for why
   the GHA step does not count).
9. **The hive path** (after review): `tests/test_work_container_refresh_int.py` and
   `tests/test_plan_repair.py` (`-m integration`, 5 tests, `-n 3`), which build server-mode hives
   through `harness.hive.server_hives` rather than `Stores.copy`. Three configurations
   (`base-unfenced`, `base-fenced`, `tc-per-worker`), two or three runs each and one kill run,
   strictly one at a time with `free -g` showing 30 GB available before each. Their private
   `TMPDIR` was on disk (`/dev/vdb1`), not tmpfs, so `/tmp left` there is bytes on disk.

**What is retained.** The factory numbers for the 82-test sample (Evidence 4-8, Evidence 9's
factory kill timings) were read from `measure.py` output that was not retained: the JSON files
lived in a scratch directory that was removed with the rest. They were not re-run. Everything
measured afterwards is committed as `measure.py` JSON under `docs/spikes/artifacts/bh-b7lqh1/
results/`: both GHA runs and the factory hive-path runs (`results/factory-hive-path/`, 8 files).

Every container, venv and scratch directory was removed afterwards, and the two pulled images
with them; `docker ps -a` shows only the host's own `gateway-*` and `buildx_buildkit_*`
containers. The `bd serve` + proxy pair the hive-path kill run left behind was stopped by its
pids (checked against the run's own scratch path first).

## Evidence

1. **The stateful key has no always-on Dolt-backed tests; `server_store`'s consumers are all in
   the integration key.** Every module that imports `harness.server_store` is marked
   `integration` (for example `tests/test_intake_hold_int.py:46`), which the stateful recipe
   excludes. No module carries `pytest.mark.dolt_server` outside the integration key. The only
   stateful-lane modules that start a real server are two opt-in `real_service` proofs that
   self-skip without `BEADS_READS_SCRATCH` / `BEADS_INTAKE_SCRATCH`
   (`tests/test_bd_session_reads_real_service.py:84`,
   `tests/test_intake_api_store_real_service.py:112`), and they call `bd init --server`
   themselves rather than `server_store`. `docs/TEST_PROCESS_POLICY.md` already notes that
   "stateful runs no fence-heavy real-Dolt suites". So the sample is the integration key's
   `server_store` consumers; both keys are routed to gh-actions today.

2. **bd external-mode settings, and where each reaches.** `bd init --server --external
   --server-host 127.0.0.1 --server-port P --prefix X` (7.6 s against an idle container) writes
   `.beads/metadata.json` with `dolt_mode: server`, `dolt_server_host`, `dolt_server_port` and
   `dolt_database`. That per-store file, not the environment, is what makes it work, because the
   harness strips the port from the environment: `own_store_env()`
   (`tests/harness/beads.py:31`) and `scrubbed_env()` (`src/beadhive/runtime/conformance/
   bdhive.py:37`, used for `bd serve`) both drop `BEADS_DOLT_SERVER_PORT`,
   `BEADS_SHARED_SERVER_DIR` and `BEADS_DOLT_SHARED_SERVER`. The settings and their reach:

   | Setting | Value in the prototype | Reaches |
   |---|---|---|
   | `metadata.json` `dolt_server_host` / `dolt_server_port` | `127.0.0.1`, the container's published port (rewritten per copy in `acquire`) | every `bd -C <store>` call, whatever its environment: harness (`server_store.bd`, `harness.beads`), product `bd` calls, `bd serve` |
   | `metadata.json` `dolt_database` | the template's name (per-store) or `<name>_<pid>_<n>` (per-worker) | the same calls, and `BdServe`'s `ServiceSpec.database` (`store_locator.server_database`) |
   | `BEADS_DOLT_SERVER_PORT` (env) | set by `ServerStore.pin_ambient_port` to the container's port | product code that spawns `bd` with the test's environment; it overrides metadata, so the sandbox's per-test port (`stateful_fixtures.py:684-714`) must still be pinned, exactly as today |
   | `BEADS_DOLT_SERVER_HOST`, `_USER`, `BEADS_DOLT_PASSWORD` | unset (defaults: metadata host, `root`, no password) | — |
   | `BEADS_DOLT_AUTO_START` | `0` (set by the plugin) | fail closed: a call that misses the container errors instead of starting a host server |
   | `bd serve` → `bd db-proxy-child` | observed argv `--backend external --external-host 127.0.0.1 --external-port <container port> --idle-timeout -1ns` | the service's own proxy fronts the container, not a local Dolt |

   Proof of reach: across every container run the peak count of host `dolt sql-server`
   processes is **0** while all 82 tests pass, including the API-route tests that start
   `bd serve` (Evidence 5). Two bd behaviours the implementation must handle:
   `bd dolt start` refuses an external server ("port N is busy but cannot identify the
   process"), so `ServerStore.start` must not call it; and every `bd` call prints a stderr
   warning that `dolt_server_port` in `metadata.json` is deprecated in favour of
   `.beads/dolt-server.port`. Moving the port to that file silences it but makes
   `bd dolt status` report "not running" (managed-server semantics), so the prototype keeps
   the metadata form. No sample test asserted on that stderr.

   Where the metadata is written matters: the harness has a second way into a server-mode store
   that never calls `acquire`. `harness.hive.make_hive(stores=...)` (behind `server_hives`)
   copies only a template's `.beads` with its own `_clone_beads_template` and then
   `Stores.adopt`s the hive's main directory; `_serve` pins the ambient port, whose
   `ServerStore.port` falls through to `start`. The first prototype patched only the
   `server_store` surface, so on that path `start` found no container and raised
   `AssertionError` (the 82-test sample has no hive-path module, so it did not show). The
   plugin now patches `_clone_beads_template` to do the same restore after the copy; the hive
   path then runs entirely against containers (Evidence 13).

3. **Database copy inside one server is cheap; directory copy is not seen.** `cp -r` of a
   database directory inside the container was not picked up by the running server
   (`SHOW DATABASES` unchanged). `CALL DOLT_BACKUP('restore', 'file:///…', '<new>')` from a
   backup made with `DOLT_BACKUP('sync-url', …)` created a full copy (data intact) in 0.13 s
   including client spawn. The template's backup is copied OUT of the container with
   `get_archive` into `<template>/.tc-backup/` (files owned by the test user) and into each
   container with `put_archive`, so no bind mount exists and no root-owned file lands on the
   host (the read-only-tree leak the fence cannot clean, `bh-6kgf7j` leak path 1).

4. **Isolation shapes (factory, per-store event log, `BH_TC_EVENTS`).**

   | Shape | Per store | Measured | Outcome |
   |---|---|---|---|
   | container per xdist worker, database per test (`per-worker`) | `put_archive` once per worker + `DOLT_BACKUP restore` | acquire median 0.12-0.15 s (max 3.7 s, the first per worker), release (`DROP DATABASE`) 0.03 s; container start 3.2-3.4 s once per worker | **chosen** |
   | container per store (`per-store`) | container start + restore | container start median 2.57 s, acquire median 2.82 s, release 0.52 s; wall +70 % (Evidence 6) | rejected: cost |
   | container per store, fresh `bd init` (no template) | `bd init --external` | 7.6-10.4 s per store (the template builds) | rejected: cost (not run as a configuration) |
   | template copied into a container | `get_archive`/`put_archive` of the template's Dolt backup | used by both shapes above | kept as the copy mechanism; a `docker commit` template image was not measured |

5. **Process counts.** Peak concurrent processes over a normal run (both baselines alike):
   5 host `dolt sql-server`, 3 `bd db-proxy-child`, plus the bd CLI calls. Container runs: 0
   host `dolt sql-server`, still 3 `bd db-proxy-child`; 8 containers at peak per-worker
   (4 Dolt + 4 Ryuk, one Ryuk per xdist worker process).

6. **Outcome table, factory** (32 CPUs, 47 GB, no swap; bd 1.4.0, Dolt 2.7.7, Docker 29.7.1;
   `-n 4`, 82 tests, every normal run green). Peak memory is host RSS + container
   `memory.current`; host PSS in brackets. `/tmp left` is the private `TMPDIR` after exit.

   | Configuration | Wall (s) | Peak memory (MB) | `/tmp` left, normal exit | After `SIGKILL`: `/tmp` left | After `SIGKILL`: processes / containers left |
   |---|---|---|---|---|---|
   | base-unfenced (today, bare pytest) | 110.6, 204.1†, 110.9 | 1942, 1912, 1944 (PSS 976-1004) | 256 MB | 95.6 MB | 4 `dolt sql-server` + 2 `bd serve` + 2 `bd db-proxy-child` / — |
   | base-fenced (today, as the gate runs it) | 121.5, 126.4 | 2021, 1869 (PSS 943-1021) | 0 | 67.1 MB (`bh-hermetic-*`) | 0 / — |
   | **tc-per-worker** | 119.7, 115.9, 116.1 | 1789, 1765, 1791 (host PSS 751-764 + containers 240-424) | 32 MB | 6.7 MB; 2.1 MB | 1 `bd serve` + 1 `bd db-proxy-child`, alive 132 s after the kill / 0 (Ryuk: all gone 12.2 s after the kill) |
   | tc-per-store | 188.0 | 1703 (PSS 765 + 202) | 32 MB | 5.3 MB | 0 / 0 (Ryuk: 12.3 s) |

   † pytest itself reported 106.1 s; the process exited 98 s later. Not reproduced in the other
   two runs and not explained; treat it as an outlier.

   - A store copy in container mode holds no Dolt data: its `.beads/dolt` directory is empty
     (bd creates it at `bd init --external`; only `bd dolt start` would fill it, and the
     prototype never calls it), so no read-only `.dolt` entries land under `/tmp`.
   - The container runs were unfenced (whether the bwrap fence would pass the Docker socket was
     not tested; retiring the fence is the point), so their `/tmp left` is pytest's own
     `basetemp` retention, like `base-unfenced`, minus the Dolt data (which lives in the
     containers). Container writable layers are on
     `/var/lib/docker` (disk, `/dev/vdb1`), not tmpfs, and go with the container.
   - The surviving `bd serve` / `bd db-proxy-child` (about 97 MB + 90 MB RSS) appear only when a
     service was live at the kill (the 50-s kill of `tc-per-store` caught none; the kill at the
     first `db-proxy-child` always does). After Ryuk removed their server they kept running.

7. **What Ryuk does and does not cover.** Ryuk removed every labelled container (Dolt and Ryuk
   alike) 11.8-12.3 s after the worker processes died, in every factory kill run that had
   containers (six), with no action from the test run. It cannot see host processes:
   `bd serve` is spawned on the host by the Beads client's owner
   (`tests/harness/bd_serve.py:155`, `beadhive_beads_client.service`), and it fork+execs a
   detached `bd db-proxy-child` started with `--idle-timeout -1ns`. Neither exited when its
   parent worker died or when its backend disappeared (both alive 132 s later). This is the same
   gap `server_store.py`'s "WHEN TEARDOWN NEVER RUNS" section documents for the unfenced path, and
   it is unchanged by moving the Dolt server into a container.

8. **Memory and wall, per-worker vs today.** Wall: 115.9-119.7 s against 110.6-110.9 s unfenced
   (+4-8 %) and 121.5-126.4 s fenced (−1-8 %). The cost is the one-off container start (3.2 s per
   worker, in parallel) and the template build's backup round trip; a per-store acquire itself
   is 0.12-0.15 s (today's copy-and-auto-start was not timed separately). Peak memory:
   1765-1791 MB against 1912-1944 MB unfenced (6-9 % lower) and 1869-2021 MB fenced (4-13 %
   lower), so 4-13 % lower across both baselines. Host RSS falls by
   400-580 MB (no host `dolt sql-server`) and the containers add 240-424 MB of `memory.current`
   (4 Dolt + 4 Ryuk; the figure includes the containers' page cache).

9. **GHA (`ubuntu-24.04`: 4 CPUs, 16 GB, Docker 28.0.4, Docker preinstalled).** Run
   [51136257569](https://github.com/beadhive/beadhive/actions/runs/51136257569), toolchain from
   `.github/actions/validate-setup` (so **bd 1.3.4**, the `scripts/toolchain.toml` pin, not the
   factory's 1.4.0; Dolt 2.7.7). Every normal run 82/82 green. One run per configuration.

   | Configuration | Wall (s) | Peak memory (MB) | `/tmp` left, normal exit | After `SIGKILL`: `/tmp` left | After `SIGKILL`: processes / containers left |
   |---|---|---|---|---|---|
   | base-unfenced | 103.6 | 1985 | 257 MB | 46.8 MB (kill at the first proxy, 12.6 s) | 4 `dolt sql-server` + 2 `bd serve` + 2 `bd db-proxy-child`, alive 277 s later / — |
   | base-fenced | 97.2 | 1847 | 4 KB | 119 MB (kill at 50 s) | 0 / — |
   | **tc-per-worker** | 96.8 | 1888 (host 1517 + containers 371) | 54 MB | 3.3 MB (kill at the first proxy, 14.1 s) | 1 `bd serve` + 1 `bd db-proxy-child` / **1 Dolt container of 8 not reaped 150 s later** |
   | tc-per-store | 143.6 | 1658 (host 1455 + 203) | 54 MB | not run | not run |

   The external-mode wiring works unchanged on bd 1.3.4. A second run,
   [51140382793](https://github.com/beadhive/beadhive/actions/runs/51140382793), repeated only
   the per-worker kill at four points (14 s, 30 s, the first proxy at 15.6 s, 60 s): every
   container was gone 11.2-11.3 s after each kill, and 1-2 `bd serve` + proxy pairs survived in
   three of the four. On the factory, early kills at 12, 15 and 19 s (two containers each) were
   all reaped in 11.8 s (a kill at 8 s came before any container existed), and the hive-path
   kill (Evidence 13) was reaped in 12.2 s. So Ryuk removed every container in 11 of 12
   container kill runs across both hosts; the one miss (GHA run 1, a Dolt container still running
   150 s after the kill) is unexplained. The candidate causes are a worker killed between starting
   a container and Ryuk acknowledging its session filter, or a failed removal. One clue: the
   unreaped container belonged to the same kill run in which the `bd serve` of worker `gw1`
   (and its proxy) survived (`results/gha-run1/tc-per-worker-kill.json`). It is only a clue: in
   three of the four run-2 kills a `bd serve` + proxy pair also survived, and every container was
   reaped there. Run 1 did not record Ryuk's log. The second run's `docker events` capture
   printed nothing for any kill, reaped or not, because the shell driver's format string sliced
   the container id (`{{slice .Actor.ID 0 12}}`) and the template failed with "index out of
   range" (run 51140382793 log); no event was ever written. The committed Python port
   (`gha_run.py`) prints the full id instead, so it does not hit that error, but it was not re-run
   on GHA.

10. **Both validate refs were deleted.** `git push origin --delete` of
    `refs/heads/bh/validate/spike-b7lqh1-96be493bb0f3` and
    `refs/heads/bh/validate/spike-b7lqh1-kills-833363140b30`; afterwards
    `git ls-remote origin 'refs/heads/bh/validate/spike-b7lqh1*'` printed nothing and the GitHub
    branches API answered 404 for both. Neither throwaway commit is on the bead branch.

11. **No Docker, no testcontainers, macOS.** With `DOCKER_HOST=unix:///nonexistent.sock` every
    store request skips: "BH_TEST_DOLT_CONTAINERS set but Docker is unreachable: Error while
    fetching server API version …" (4 skipped, 2.3 s). Without testcontainers importable: "…
    testcontainers is missing: No module named 'testcontainers'" (4 skipped). No host
    `dolt sql-server` was started in either. These skips were verified **on the factory only**.
    The first attempt surfaced a prototype bug: the template's `seal` ran in a `finally` and
    masked the skip with `FileNotFoundError`. It was fixed in the plugin after GHA run 1 was
    pushed, so GHA's no-Docker step ran the pre-fix plugin and reported **4 errors, not 4 skips**;
    GHA proves nothing about the skip. After the hive-path extension the factory check was
    repeated over `test_intake_hold_int.py` + `test_work_container_refresh_int.py`: 7 skipped
    with each reason (4 store-path, 3 hive-path), 2.6 s. macOS was not run. Both images publish
    `linux/arm64` and `linux/amd64` manifests (`docker buildx imagetools inspect`), so Docker
    Desktop or colima on Apple silicon can run them; testcontainers finds either through
    `DOCKER_HOST` or the default socket. Without one, the tests skip with the reason above.

12. **Exposure.** The Dolt container lets `root` in with no password from any host
    (`DOLT_ROOT_HOST=%`, needed because published-port traffic arrives from the bridge
    gateway), but the port is published on `127.0.0.1` only, so it is reachable exactly as
    today's bd-started servers are. testcontainers publishes Ryuk's control port (8080) on all
    interfaces by default; an implementation should bind it to loopback or accept it. Probes
    used no secrets at all.

13. **The hive path runs against containers too (factory, after review).** With the plugin
    patching `_clone_beads_template` (Evidence 2), `tests/test_work_container_refresh_int.py` and
    `tests/test_plan_repair.py` (`-m integration`, 5 tests, `-n 3`) pass 5/5 in every container
    run with **0** host `dolt sql-server` processes at peak, 3 Dolt containers (6 with Ryuk) and
    3 `bd db-proxy-child` (the hives' `bd serve`, API route), so worktree claims, submits, merges
    and `plan repair` all reach the container through the copied metadata. JSONs in
    `results/factory-hive-path/`; `TMPDIR` on disk.

    | Configuration | Wall (s) | Peak memory (MB) | `TMPDIR` left, normal exit | After `SIGKILL` |
    |---|---|---|---|---|
    | base-unfenced | 67.2, 66.3 | 1686, 1725 (PSS 924-933) | 23 MB | not run |
    | base-fenced | 70.2, 71.9 | 1587, 1620 (PSS 925-937) | 4 KB | not run |
    | **tc-per-worker** | 74.4, 72.0, 74.8 | 1493, 1503, 1509 (host PSS 715-721 + containers 191-196) | 6.1 MB | kill at the first proxy (24.3 s): every container gone 12.2 s later; 1 `bd serve` + 1 `bd db-proxy-child` still alive 72 s later (stopped by pid by hand); 2.2 MB left |

    Wall is **+7-13 %** against unfenced and **+0-7 %** against fenced, worse than the 82-test
    sample's (Evidence 8). With 5 tests on 3 workers the fixed costs weigh more: one container
    start per worker (median 3.1 s), the one template build (7.9-8.0 s, `bd init --external` and
    the backup round trip). A hive's restore is a median 0.23 s (max 3.4 s, the first per
    worker), release 0.03 s. Peak memory is 10-13 % lower than unfenced and 5-8 % lower than
    fenced. The `bd serve` survivor is the same gap as Evidence 7, on the hive path.

## Verdict — **partial GO**: containers for `dolt sql-server`; (a) waits on containing `bd serve`

**What is a GO.** The `dolt sql-server` half works on both harness paths. With bd's
external-server metadata per store, every bd call the harness, the product and `bd serve` make
reaches a containerised server: 0 host `sql-server` processes, 82/82 green on the store path
(`Stores.copy`/`acquire`) and 5/5 on the server-mode hive path (`server_hives`, Evidence 13),
the latter only after the plugin also patched `harness.hive._clone_beads_template`. A container
per xdist worker with a database per test is within 4-8 % of today's unfenced wall time and no
slower than today's fenced run on the 82-test sample, and 4-13 % lower in peak memory. On the
small hive-path sample (5 tests) the fixed costs show: +7-13 % wall against unfenced, +0-7 %
against fenced, 5-13 % lower peak memory. Ryuk removed the containers about 12 s after a
`SIGKILL` with no help from the run in 11 of 12 container kill runs.

**`/tmp`, against both baselines.** A container run keeps no Dolt data under `TMPDIR`: on a
normal exit it leaves 32 MB on the factory (54 MB on GHA), pytest's own `basetemp` retention,
against 256 MB for today's unfenced run. Against the **fenced** baseline, which is what the gate
runs, it is worse on a normal exit: the fence leaves 0 (4 KB on GHA) because it discards its whole
scratch, and the container runs here were unfenced. After a `SIGKILL` the order flips: under 7 MB
for containers against 67 MB fenced (119 MB on GHA) and 96 MB unfenced, because the fence's
scratch outlives a killed run while a container's data goes with Ryuk. So the containers alone
do not beat the fence on a clean exit; an implementation should set pytest's `basetemp`
retention (or the run's own `TMPDIR` cleanup) to close that 32 MB.

**What is not a GO yet.** Acceptance (a) is not met by containers alone: **`bd serve` and its
`bd db-proxy-child` are host processes** and survive a `SIGKILL` (one pair, ~190 MB RSS, alive
132 s later on the store path and 72 s later on the hive path), as they do today without the
fence. The container shape neither causes nor fixes that (Recommendation 3). Ryuk missed one
Dolt container in 12 container kill runs (Evidence 9), so it is the primary reaper, not a
guarantee (Recommendation 2). The per-store shape is rejected on cost (+70 % wall).

On GHA (`ubuntu-24.04`, bd 1.3.4) the store path holds the same way: Docker is preinstalled,
the per-worker run is as fast as the fenced baseline (96.8 s against 97.2 s) at about the same
peak memory (1888 against 1847-1985 MB), and `/tmp` keeps no Dolt data. The hive path and the
no-Docker skip were not run on GHA (Evidence 11, 13).

## Recommendation

An implementation molecule for direction B of `bh-6kgf7j`, in this order:

1. **Container store backend in the harness** (test code only): the per-worker shape behind the
   surface the prototype patched, so the consuming modules need no edit. That surface is two
   entry points, and both are required work:
   - `tests/harness/server_store.py` (`init_server`, `seal`, `acquire`, `server_port`,
     `stop_server`, `ServerStore.start`);
   - **`tests/harness/hive.py`'s server-mode routing**: `_clone_beads_template` copies a
     template's `.beads` without `acquire`, and `_serve` / `Stores.adopt` take the copy as it
     is. The backend must provision there too (or `make_hive` must go through `acquire`), or
     every `server_hives` test fails at `ServerStore.start`.

   Consumers, by grep of `tests/` (excluding `tests/harness/`): **16 modules** route through
   `server_store`. 14 import it directly or through `harness.integration_templates`'
   `intake_store_template` (`test_agf_modalities`, the three `test_backfill_*_int`,
   `test_intake_{bead_store,dimension_reset,hold,investigate,link,milestones}_int`,
   `test_integration_templates_int`, `test_localloop_int`, `test_store_target_scoping_int`,
   `test_work_readiness_int`); 2 more reach it only through `server_hives`
   (`test_plan_repair`, `test_work_container_refresh_int`). Two conformance modules
   (`test_runtime_conformance`, `test_seat_manager_conformance`) use `shared_bd_hive`, whose
   `BdHive` runs its own `bd init --server` in product conformance code, outside this surface:
   a separate item. Other modules that call `bd init --server` themselves (for example
   `test_hive_forward_int`, `test_hq_backup_server_mode_int`) are outside it as well.

   Include: `BEADS_DOLT_AUTO_START=0`, template backup copied out with `get_archive` (never a bind
   mount), `ServerStore.start` without `bd dolt start`, loopback-only ports, the skip-with-reason
   when Docker or testcontainers is missing, `basetemp` retention for the 32 MB above, and
   testcontainers as a test-group dependency.
2. **Decide what backs Ryuk.** For the unexplained miss (Evidence 9) the cheapest backstop is a
   run-start `docker rm -f` of containers that carry the harness's own label but no live
   session: a label filter, not process parsing. It is still a sweep, so the decision bead
   should weigh it against `bh-6kgf7j`'s "no scratch sweeper" direction (written for the fence's
   tmpfs scratch, which this would not touch). The alternative is to accept a rare container
   left on a disk-backed Docker root.
3. **Contain `bd serve` and its proxy** before the fence is credited with nothing to do. Options,
   cheapest first: (i) start `bd serve` with a parent-death signal (it is a direct child of the
   worker, `BdServe` keeps its `Popen`; a test-lane wrapper named by `BH_TEST_BD`, which `BdServe`
   already honours, can set it without product code) and ask upstream for a proxy that exits with
   its service or takes an idle timeout from `bd serve` (it is started with `--idle-timeout -1ns`
   today). Two limits of `PR_SET_PDEATHSIG` bound (i): it fires when the parent **thread** that
   spawned `bd serve` exits, not the parent process, so `BdServe` must spawn from a thread that
   lives as long as the worker (the main thread, not a fixture helper thread); and it is not
   inherited across `fork`, so it does **not** reach the detached `bd db-proxy-child` that
   `bd serve` fork+execs. The proxy still needs the upstream change, or (ii); (ii) run `bd serve`
   inside the Dolt container (needs a bd binary for the image: the factory's is dynamically
   linked against Nix glibc); (iii) keep the API-route tests on the fenced/GHA path until (i)
   lands. A pid-file sweep of proxies is the kind of home-grown cleanup `bh-6kgf7j` rules out.
4. **Decide the default per host**: containers wherever Docker answers (factory, GHA, macOS with
   Docker Desktop/colima), the skip otherwise; do not fall back silently to host servers.
5. Leave `docker commit` template images and the remaining consumers' specifics to that
   molecule's own measurements. This spike ran 10 of the 16 modules (the 8-module, 82-test
   store-path sample and the 2-module, 5-test hive-path sample); not run: `test_agf_modalities`,
   `test_backfill_cli_int`, `test_backfill_source_passes_int`, `test_intake_investigate_int`,
   `test_integration_templates_int`, `test_localloop_int`, and the conformance `BdHive` path.

If the decision bead calls NO-GO instead (for example on the `bd serve` gap), the cheapest
substitute is to keep the fence and the GHA routing as they are and to add only the container
backend for the `sql-server`, which alone removes the Dolt trees from tmpfs (Evidence 6).
