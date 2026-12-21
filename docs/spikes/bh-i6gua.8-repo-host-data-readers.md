# Spike `bh-i6gua.8` — finding every test that reads repo or host data; an enforced marker

**Bead:** `bh-i6gua.8` · **Seat:** `dev/sel8` · **Type:** research-only
(no product code, no test edits)
**Feeds decision on:** the `bh-i6gua` decision bead (spike S2 of the re-scoped molecule), and
prerequisite 1 of
[selective-stateful-runs-no-go-adr.md](../design/selective-stateful-runs-no-go-adr.md)
("a declared, enforced marker on every test that reads the repository or host as data, replacing
the regex floor").

## Question

Can we find, mechanically and completely, every test in the stateful lane that reads the source
tree, the git index or the host as data, and turn that finding into an enforced marker check that
replaces the bh-7uaoi regex floor?

The spike answers six things, one per acceptance row: how many tests read repo, git or host data
(listed by module); how that set compares with the regex floor and with bh-7uaoi's four known
misses; what the detecting hook costs on the lane; which false positives and false negatives the
hook has; how an enforced marker would fail and where it would run; and GO or NO-GO on the marker
as ADR prerequisite 1.

It does not ask whether selection should be built (that is the molecule's decision bead, with S1
coverage and S3 change-class policy), and it changes no gate profile, key catalog, selector, test
or conftest.

## Method

### The probe

A pytest plugin, `sel8_audit`, kept in scratch
(`/data/bees/beadhive/scratch-builds/disp-select/sel8/plugin/`, never committed), loaded with
`PYTEST_ADDOPTS="-p sel8_audit"` and a scratch `PYTHONPATH`. `tests/conftest.py` was not touched.
In each xdist worker it installs `sys.addaudithook` and records, per test and per phase (setup,
call, teardown):

- path events: `open` (read or write, from mode or flags), `os.listdir`, `os.scandir`,
  `glob.glob`, `sqlite3.connect`. Each path is classified as the checkout (`src/`, `tests/`,
  `scripts/`, `docs/`, `packages/`, `crates/`, `.beads/`, root files), the checkout's git
  directory, or a host path (`/proc`, `/sys`, `/etc/beadhive`, `/etc`, the bh home, `$HOME`,
  other). Temp directories (`tmp_path`, `$TMPDIR`, `/tmp`), the venv, the interpreter, `/usr`
  and `__pycache__` are excluded;
- process events: `subprocess.Popen`, `os.posix_spawn`, `os.exec`, `os.system`. It records the
  tool (`git` with its subcommand, `bh`, `python -m beadhive`, `just`, a repo script, other) and
  where it points (the checkout, `--global`, the bh home, elsewhere), from `cwd`, `git -C` and the
  `init`/`clone` target. Only `argv[0]` and the git subcommand are kept, never the full argv;
- the reading frame: the innermost frame inside the checkout (the code that did the read) and the
  nearest `tests/` frame. This separates test code, harness, repo scripts and product code;
- the fixture on the stack and each test's fixture closure, so a session- or module-scoped
  fixture's read can be attributed to every test that uses it;
- environment variable names read through `os.environ` (names only, never values), per test.

Opens made by the import system (`<frozen importlib…>` frames) and by pytest's assertion
rewriting are skipped. So are events outside a test phase (collection, session start), which go
to a per-session bucket.

The probe went through three versions. Each fix came from reading the previous run's output:

| Version | Change | Why |
|---|---|---|
| v1 | first lane run | attributed reads to the nearest `tests/` frame and resolved every relative path against the cwd |
| v2 | records the innermost reader frame; skips `os.open` of a bare relative name; skips nested pytest runs; tolerates a read-only output directory | v1 counted `shutil.rmtree`'s `dir_fd` opens of a temp tree as reads of the checkout, credited product reads of package data to the test, and broke `test_hermetic_fence`'s nested pytest (Evidence 5) |
| v3 | treats only the 3 direct caller frames as import machinery (and adds `importlib.metadata`, `pkgutil`); attributes import-time reads to the test module | v2 dropped reads made by test-module code that runs during import (Evidence 6) |

### Runs

Every heavy run was taken under the shared validation lock
(`flock -o …/validation.lock`), with field 2 of `/proc/loadavg` read inside the lock immediately
before the run and required to be ≤ 12 (two attempts found 16.17 and 15.09 and stopped without
running). All runs used the lane's own recipe or its exact pytest command, inside
`scripts/hermetic.sh`, with `BH_DOLT_SLOTS=12` and at most 4 workers. Tree: this bead's branch at
`c8a3c162` (local `main`).

| Run | What | Workers | Result |
|---|---|---|---|
| R1 | `just stateful-native` with probe v1 (`BH_GRANT_CPUS=4`) | 4 | 19,323 passed, 2 failed, 98 skipped, 1,935.2 s pytest wall |
| R2 | the same with probe v2 (**the dataset used below**) | 4 | 19,325 passed, 0 failed, 98 skipped, 1,880.9 s pytest wall |
| R3 | probe v3 over the 147 modules where static and dynamic signals disagree | 4 | not run: it got the lock once at load 15.09 and stopped, then was withdrawn to free the shared lock. Import-time reads are sized statically instead (Evidence 6), and v3 was checked by a two-module smoke run |
| O1 | overhead, 46 modules (1/16 of the lane), order off · record · noop · record · off | 4 | below |

The lane collects 19,423 tests in 740 modules (`-m "not integration and not pants_profile"`,
minus the 118 root-composition modules the lane ignores). That is the denominator throughout.

### Definitions used for counting

- **Explicit reader:** the reading frame is test code, harness code (`tests/harness`,
  `conftest`, `stateful_fixtures`) or a repo script the test drives (`scripts/…`). The test also
  counts when it starts `git`, `just` or a repo script with the checkout as its target, or when it
  uses a shared-scope fixture that read the checkout. Reads of only `tests/fixtures/**` are
  reported apart (the bead excludes fixtures).
- **Product-mediated reader:** the reading frame is in `src/` or `packages/`, split by what it
  read: its own package resources (`src/beadhive/**` non-`.py`), the checkout beyond package
  resources, the checkout's git directory, or the host.
- **Hermeticity leak:** a product-mediated read of the real clone's own state that the product
  reached by resolving the process cwd or a relative path, not a path the test handed it. Six
  sites, listed in Evidence 4. A leak is a bug to fix, not a dependency to declare.
- **Product noise:** a product-mediated read of a source file that is not a data dependency:
  formatting a log record with a traceback pulls source lines through `linecache`
  (`src/beadhive/log.py:132`), and `entry_points()` / `pkgutil.iter_modules` list `sys.path`
  directories (FP3).
- **Genuine checkout reader:** an explicit checkout reader (less two spawn false positives:
  `git config --file <tmp>` and `git check-ref-format`, Evidence 4), plus a product-mediated read
  of the checkout that is neither a leak nor noise, plus an import-time read of the checkout
  (Evidence 6). This is the initial `reads_repo` list the Recommendation proposes.
- **Round-1 marker set:** explicit readers plus every product-mediated read of the checkout, git
  directory or host, leaks included. It is kept as a reference row only. Package resources are in
  neither set (FP6 in Evidence 4).

### Static cross-check

`static.py` (scratch) parses every `tests/**/*.py` with `ast` and records per module: the bh-7uaoi
floor regex verbatim; a repo-root anchor (`__file__`); repo path literals (`src/`, `docs/`,
`pyproject.toml`, …); `git` argv literals; host path literals and `Path.home()`/`expanduser`;
`inspect.getsource`/`importlib.resources`/`.__file__`; `bh`/`python -m beadhive` argv; and imports
of harness modules that have one of these signals. "Static-broad" is any of floor, root anchor,
repo literal, introspection or harness reader.

All scripts, raw JSONL, JUnit reports and logs are in
`/data/bees/beadhive/scratch-builds/disp-select/sel8/`. `analyze2.py` produces the round-1
numbers from `full-record2/`. `r4.py` re-reads the same R2 records for the leak, noise and
genuine split, the enforced-set size and the floor comparison (output in `r4.out`); no new lane
run was needed.

## Evidence

### 1. How many tests read repo, git or host data

Denominator: 19,423 tests in 740 modules, 7,370.5 s of summed test time (R2, 4 workers).

| Set (R2) | Tests | Share of tests | Modules | Summed test time |
|---|---:|---:|---:|---:|
| **Explicit readers** (test, harness or repo-script code reads the checkout, its git directory or the host; or starts `git`/`just`/a repo script on the checkout; or uses a shared fixture that did) | **1,341** | **6.9%** (1,341 / 19,423) | 183 | 884.6 s (12.0%) |
| of which read the checkout | 1,330 | 6.8% | 176 | 872.8 s |
| of which read only the host (`/proc/<pid>` and the like; 7 modules have no checkout reader) | 11 | 0.06% | 9 | 11.8 s |
| of which are spawn false positives (`git config --file <tmp>` at `tests/test_gitauth.py:30`, `git check-ref-format` at `tests/test_work_backup.py:135`) | 12 | 0.06% | 2 | 3.0 s |
| Product-mediated checkout reads that are neither leaks nor noise, not already explicit | 61 | 0.3% | 7 (1 not already explicit: `test_native_impact_map.py`) | 69.0 s |
| Import-time checkout reads, not seen by probe v2 (Evidence 6) | 54 | 0.3% | 2 | 13.2 s |
| **Genuine checkout readers** (explicit checkout readers less the 12 false positives, plus the two rows above): the initial `reads_repo` list | **1,433** | **7.4%** | **177** | **952.0 s (12.9%)** |
| Hermeticity leaks: product reads the real clone's state through the cwd (Evidence 4), none of them genuine | 93 | 0.5% | 17 | 38.5 s |
| Product noise only (traceback source lines, `entry_points`/`pkgutil` scans) | 10 | 0.05% | 5 | 2.6 s |
| Product host probes (mostly `validation_memory.py:144` `/proc/meminfo`, `:239` `/sys/fs/cgroup`) | 404 | 2.1% | 38 (34 not already explicit) | 1,143.5 s |
| `bh` or `python -m beadhive` started with the checkout as cwd, test not genuine | 357 | 1.8% | 20 | 1,139.6 s |
| Product runs `git` with the checkout as cwd, test not genuine, not a leak, no `bh` child | 187 | 1.0% | 39 | 116.8 s |
| **Would fail `enforce` under the verdict's own conditions, before any fix** (genuine, leaks, `bh` children, product `git` on the checkout; host reads only warn) | **2,070** | **10.7%** | **241** | **2,246.9 s (30.5%)** |
| For reference: the round-1 marker set (explicit plus every product-mediated checkout, git-directory or host read, leaks included) | 1,888 | 9.7% | 228 | 2,115.1 s (28.7%) |
| For reference: the round-1 marker set plus `bh` children in the checkout | 1,923 | 9.9% | 232 | 2,170.8 s (29.5%) |
| Not counted: product reads of its own package resources (FP6) | 957 | 4.9% | 95 | |
| Any recorded checkout or host read after the false-positive filters | 2,637 | 13.6% | | 2,544.1 s |
| Excluded, as the bead asks: reads only `tests/fixtures/**` at run time; at import time | 147; 127 | 0.8%; 0.7% | ; 3 | |

The explicit share asked for is **1,341 of 19,423 tests (6.9%)**, in **183 of 740 modules
(24.7%)**. The appendix lists all 183 modules with counts. R2's probe (v2) could not see
import-time reads (FN4). Adding the 2 modules that read the checkout only at import (54 tests,
Evidence 6) gives **1,395 of 19,423 (7.2%)**, in 185 modules. The genuine checkout share, the
number the marker has to cover, is **1,433 tests (7.4%) in 177 modules**.

What the explicit readers read (tests, from the per-test categories): `docs/` 449 (schemas,
design JSON, guides), `src/` 369, root files 202 (`justfile` 63, `pyproject.toml` 32,
`.github/workflows/release.yml` 30, `server.json` 22), `tests/` outside `fixtures/` 131 (for
example `tests/fixture_config.yaml`, 99 tests), `scripts/` 91, `packages/` 11, `crates/` 11, and
git on the checkout itself: `ls-tree` 11, `cat-file` 8, `rev-parse` 7, `config` 6,
`check-ref-format` 6, `show` 5, `ls-files` 4, `log` 3, `grep` 1. Host reads by test code are rare:
`/proc/<pid>` 11, the bh home 2, other 4.

Split of the 1,433 genuine readers by what a selector would have to react to: 853 tests
(759.2 s, 10.3% of summed time) read code, config or git as data (`src`, `tests`, `scripts`,
`packages`, `crates`, root files, git), so every Python change would select them. 452 tests
(153.6 s) read only `docs/`. 127 tests (36.7 s) only start a repo script or tool in the checkout.
1 test (2.5 s, `test_operator_sse.py:831`) runs a repo Python script and otherwise reads only
`tests/fixtures/**`.
The four rows sum to 1,433. (Round 1 split its 1,505-test set as 958 + 408 + 127 = 1,493; the
other 12 were 11 host-only readers and that 1 fixture-only test.)

### 2. Against the regex floor and bh-7uaoi's four known misses

At module level, over the 740 lane modules (the floor is per module):

| | Modules |
|---|---:|
| Floor matches | 103 (bh-7uaoi counted 80-84 on its smaller reference lane) |
| Floor ∩ genuine checkout readers | 74 |
| Floor only, no genuine checkout read | 29 |
| **Genuine checkout readers not matched by the floor** | **103 of 177** |
| For reference: explicit modules not matched by the floor | 109 of 183 (includes the 7 host-only and 2 false-positive modules) |
| For reference: round-1 marker set not matched by the floor | 150 of 228 (includes 34 host-probe-only and the leak modules; not comparable) |

The comparable figure is the first bold row: the floor never matched **103 of the 177 modules
that genuinely read the checkout**. Round 1 reported 150, which counted modules whose only reads
are host probes or hermeticity leaks; neither is something a selection floor should match.

Of the 29 floor-only modules, 4 have reads that are not genuine checkout reads:
`test_doctor.py` (the `marketplace.json` leak and host probes), `test_hq_git_broker.py` (test code
reads `/proc/<pid>`), and `test_mcp_catalog_projection.py` and `test_worktree_local_reclaim.py`
(host reads). Two of them, `test_doctor.py` (10 tests) and `test_mcp_catalog_projection.py` (1),
also run product `git` with the checkout as cwd (`run.py:425`, Evidence 4). Of the other 25, 24
matched on a pattern that is not a data read and 1 is a real read the hook did not see:

- `/ "src"` on a temp tree or in a child's `PYTHONPATH` (7): `test_cli_fastpath.py`,
  `test_cli_fastpath_bd.py`, `test_cli_fastpath_work.py` and `test_dolt_server_sweep.py`
  (`ROOT / "src"` on a child Python's `PYTHONPATH`: it loads code, not data, and is prerequisite 3's
  problem), `test_config_claude.py`, `test_corpus_fingerprint.py` and `test_install_plane.py`
  (`tmp_path / "src"`);
- `rglob(` over a temp or fixture tree (13): `test_daemon_auth.py`, `test_daemon_factory.py`,
  `test_hive_archive.py`, `test_host_provision.py`, `test_host_runtime_launcher.py`,
  `test_hq_authority_backend.py`, `test_intake_checkpoints.py`,
  `test_intake_import_composition.py`, `test_local_runtime_parity.py`, `test_release_assets.py`,
  `test_release_flow.py`, `test_seat_manager_parity.py`, `test_storage_migrate.py`;
- a `"src/beadhive…"` string used as test data (3): `test_open_overlap.py`, `test_pants_ci.py`,
  `test_trivial_change_policy.py`;
- `ls-files` against a temp repo: `test_onboard_dag.py`;
- `inspect.getsource` of an already imported module: `test_hive_sync_loop.py:516`. This is a
  real read of `src/beadhive/work_submission.py`, but `linecache` had the file cached, so no open
  happened (false negative class FN5). The import closure already covers it, because the test
  imports the module it reads. It is not on the initial `reads_repo` list. The proposed guard
  clears `linecache` per test (FN5), so it would see this read, and it exempts it under the
  Classification rule in the Recommendation: an open made by `linecache` of the `.py` source of a
  module in the test module's static import closure. The import closure selects those tests
  anyway.

Floor misses among the explicit modules include the largest readers: `test_wire_schemas.py`
(96 of 119 tests: `docs/schemas` plus `git rev-parse`/`cat-file`/`show` on the checkout),
`test_host_runtime_spec.py` (89 of 93, `docs/`), `test_bh.py` (47 of 106, `tests/` data),
`test_osv_license_gate.py` (33 of 37, runs `scripts/osv-license-gate.sh`), `test_config_dotted.py`
(29 of 33), `test_run_journal_contract.py` (23 of 23), `test_release_transaction.py`,
`test_hermetic_fence.py`, `test_main_gate.py` and `test_sync_shim_version.py`. Each reads the
checkout by a path join or a subprocess the floor's patterns do not name.

bh-7uaoi Evidence 6 counts four missed **runs**: `run-9d91b21f4410…`, `run-02546f3371dd…`,
`run-f2839de2c944…` and `run-b85e83a840fb…`. Their recorded JUnit names four distinct failing
**tests**: one in the first run, the same two `test_dependency_ledger.py` tests in each of the
second and third, and one in the fourth. The table is per test:

| Known miss | Floor | Audit hook (R2) |
|---|---|---|
| `test_bd_invocation_seam.py::test_source_has_no_unjustified_raw_bd_invocations` | yes (`ast.parse(`) | **yes**: test code at `:82-83` lists and opens `src/beadhive/**/*.py` |
| `unit/modules/config/test_dependency_ledger.py::test_checked_config_dependency_ledger_is_current` | yes (`ast.parse(`) | **yes**: the session fixture `rendered_ledger` reads `src/`, `tests/` and `docs/` during this test's setup |
| `…::test_dependency_ledger_records_indirect_adapter_patch_points_exactly` | yes (same module) | **only through the fixture closure**: no read happens in its own phases, because the session fixture already ran on that worker. A per-test hook alone misses it (FN3) |
| `test_storage_migrate.py::test_tracked_gitignore_fixture_is_hermetic_under_global_excludes` | yes, by luck: `rglob(` and `ls-files` on its own temp repo (`:1265`, `:1274`) | **no, and correctly so**: every git call targets its temp repo. The failure was git background maintenance leaving `.git/objects/maintenance.lock` in that temp repo (fixed by `bh-kisic`), which is host behaviour, not a data read |

So the hook, with fixture-closure propagation, finds the three tests that were data reads, which
covers three of the four runs. The fourth run's test is outside what any read detector, or any
marker, can cover.

### 3. Hook overhead on the lane

- **In-process recording time (R2):** 24.15 s of hook time over 7,370.5 s of summed test time
  (**0.33%**), for 1,457,437 handled events (75 per test on average).
- **Paired subset runs.** Pytest wall time and summed per-test time from JUnit, same command
  as the lane, 4 workers, under the lock, at load 4.9-5.4 (table below).

| Run | Tests | off | noop hook | recording hook | Recording vs off |
|---|---:|---|---|---|---|
| O1 (46 modules) | 1,089 | 59.32 s / 59.18 s wall; 166.4 / 165.7 s summed | 61.73 s; 172.8 s | 62.76 / 61.62 s; 178.8 / 176.4 s | **+5.0% wall, +7.0% summed** |

- **Where the cost comes from.** A hook that returns at once (`noop`) costs +4.2% wall
  and +4.1% summed time on its own. CPython calls a Python-level audit hook for every audited
  event (`builtins.id`, `sys._getframe`, `compile`, `exec`, `object.__getattr__`, imports, …), so
  most of the cost is the call itself, not the recording. Recording adds about 1-3 points on top.
- The two full runs (R1 1,935.2 s, R2 1,880.9 s) both had the hook on, so they are not an
  overhead measure. They differ by 2.9% on their own.

### 4. False positives and false negatives

False positives are recorded reads that are not a data dependency of the test. Counts are tests
in R2 that had at least one such event. FP1-FP5 were removed before counting. FP6 is never
counted, and FP8 and FP9 are separated out in `r4.py`. The genuine set in section 1 is net of all
of them; FP7 is not separable in R2 (below).

| FP class | Tests | Example | Handling |
|---|---:|---|---|
| FP1 `dir_fd`-relative `os.open` (the audit event carries a bare name, not the directory) | 392 | `shutil.rmtree` of a temp git tree opens `refs`, `objects`, `info`, … by `dir_fd`; v1 resolved them against the cwd (the checkout) | skip bare relative `os.open` (v2) |
| FP2 a symlink-safe directory walk starting at `/` | 189 | `contract_release.py:800` opens `/` then each path component | ignore `/` |
| FP3 `sys.path` scans by `importlib.metadata` / `entry_points` | 167 | `src/beadhive/modules/config/application/plugin_settings.py:247` `entry_points()` lists `src/`, every `packages/*/src` and every `tests/**` directory pytest prepended to `sys.path` | skip `importlib.metadata` and `pkgutil` frames (v3) |
| FP4 an absolute path that does not exist (a fake path in a test) | 30 | `store_locator.py:67` reads `/hive/.beads/metadata.json` for `test_engine.py` | drop missing paths |
| FP5 import machinery (`FileFinder` listings, source and `.pyc` opens) | filtered at source | a lazy `from beadhive import validation_ledger` in `stateful_fixtures.py:641` lists `src/beadhive/modules/state/…` | frame filter |
| FP6 the product reading its own package resources | 957 | `kernel/plugins/builtins.py:31` reads `kernel/plugins/manifests/*.json` through `importlib.resources` (741 tests); `hq_sql_signatures.py:390` (146); `config_paths.py:465` (`assets/`, `templates/`) | not counted. The file belongs to the module that reads it, so a selector can map it by ownership |
| FP7 `git config --file <path>` launched by the product with the checkout as cwd | part of the 458 product-`git` tests; R2 kept no argv, so it cannot be split from the `run.py:425` leak below | `gitauth.py:104` (through `run.py:425`) | the probe took cwd as the target; the guard must use the `--file` / `-f` target |
| FP8 log formatting reads source lines | 6 tests with no other read (plus `hq_why.py:176` `pkgutil.iter_modules`, an FP3 case, 4 tests) | `src/beadhive/log.py:132` (`emit`) formats a record whose traceback or stack pulls source lines, so `linecache` opens `src/beadhive/host_daemon.py`, `intake_discovery.py`, the test file | match by reader site: the innermost checkout frame is `log.py:132` (as `r4.py` did), not any `linecache` / `traceback` frame, which would also hide `inspect.getsource` reads (Classification) |
| FP9 a test spawns `git` on the checkout but reads nothing from it | 12 (2 modules) | `tests/test_gitauth.py:30` `git config --file <tmp>`; `tests/test_work_backup.py:135` `git check-ref-format` (a pure string check) | the `--file` target rule, and `check-ref-format` on the spawn rule's exception list |

Hermeticity leaks are true positives that a marker should not bless. The product resolves the
checkout from the process cwd, or a relative path against it, during a test and reads the
operator's real clone. None of the 93 tests involved (17 modules) is a genuine reader. But 71 of
them (13 modules: `test_guard_primary_epoch.py` 33, `test_doctor.py` 9, `test_setup.py` 8,
`test_cli.py` 4, and 9 more) also have product `git` running with the checkout as cwd
(`run.py:425`, below). Fixing the leak sites alone removes only the other 22 tests (5 modules)
from the enforce-failing set; fixing the leaks and the `run.py:425` cwd removes all 93 from it.
(13 + 5 modules is 18, not 17, because `test_doctor.py` is on both sides: 9 of its leak tests
have `run.py:425` git and 2 do not.) 20 of the 93 also have product host reads; those stay in the
guard's report as summary warnings, which never fail a test:

| Leak site | What it reads | Tests | Modules |
|---|---|---:|---|
| `hive_forward.py:935` | `<git-common-dir>/bh/forward.json` of the real clone | 40 | 6: `test_guard_primary_epoch.py` (33), `test_bh.py` (3), `test_dispatch_loop_owner.py`, `test_engine.py`, `test_hub.py`, `test_service_extraction.py`; 3 of them have no explicit reader |
| `config_paths.py:504` | the checkout's `.claude-plugin/marketplace.json` | 24 | 6: `test_doctor.py` (11), `test_cli.py` (4), `test_doctor_channels.py` (3), `test_machine_json.py` (3), `test_hitch_plugin.py` (2), `test_mcp_doctor_resource.py` |
| `hq_authority_enforce.py:212` | a relative `s.json` (the settings path) against the cwd | 16 | `test_hq_authority_expiry.py` |
| `store_locator.py:67` | the checkout's `.beads/metadata.json` (the real hive's tracker metadata) | 15 | 6: `test_setup.py` (8), `test_setup_manifest.py` (3), `test_bh.py`, `test_dolt_fix_advisory.py`, `test_engine.py`, `test_service_extraction.py` |
| `fence_data.py:810` | `.dolt/noms/manifest` under the checkout | 3 | `test_bh.py`, `test_engine.py`, `test_service_extraction.py` |
| `hq_control_plane.py:646` | a relative `protected` authority anchor | 1 | `test_frame_eligibility.py` |

Two more cwd problems are not counted as leaks because R2 cannot tell them apart from false
positives, but the spawn rule (verdict condition 1) still fails them:

- the product runs `git` with no cwd (`run.py:425`), so the checkout's `.git/config` and refs are
  in scope, for example `identity.py:313` `git config user.name`. 458 tests in 54 modules; 187 of
  them (39 modules) have no genuine read, no leak and no `bh` child. By subcommand: `config` 140
  (mixed with FP7), `rev-parse` 24, `workspace` 16 (the external `git workspace` command, which
  works on `$GIT_WORKSPACE`, not the checkout), `ls-remote` 7, `remote` 1. The largest are
  `test_local_only_hives.py` (43) and `test_onboard_dag.py` (24);
- tests start `bh` or `python -m beadhive` with the checkout as cwd: 358 tests in 21 modules, of
  which 357 (20 modules, 1,139.6 s) have no genuine read. `test_work.py` alone has 214, then
  `test_work_shared_land.py` (27) and `test_seat_manager.py` (18). Whether each child reads the
  checkout is not visible in-process (FN1).

One host-side leak needs no fix inside the gate: `tests/test_plugin_settings.py:32` imports
`beadhive.config`, `hq` and `hq_sql_config`, and that import makes product code read the real
`~/.beadhive/config.yaml` and `hq-sql-floor.json` (read only). It showed in an unfenced smoke run.
Inside the hermetic fence `$HOME` is an empty tmpfs, so the gate never sees this read.

False negatives are data reads the hook cannot see:

| FN class | Size in this lane | Example | Can it be closed? |
|---|---|---|---|
| FN1 reads inside child processes | 358 tests start `bh` / `python -m beadhive` with the checkout as cwd (21 modules); 29 run `just`; 127 run a repo script or tool; 487 run `git` on the checkout | `test_local_install.py:242` runs `just --dry-run`, so the child reads the `justfile`; `test_osv_license_gate.py:192` runs `scripts/osv-license-gate.sh` | **yes, fail-closed**: the hook sees every spawn with its cwd and target, so a spawn on the checkout counts as a read. Python children can also install the hook from a `sitecustomize` on a scratch path and attribute themselves through the inherited `PYTEST_CURRENT_TEST` |
| FN2 `stat`-family calls (`exists`, `is_file`, `stat`, `access`, `readlink`) are not audited | the static scan found 4 lane tests with stat-only lines, and all 4 also had audited reads; 2 more are outside the lane | `test_frame_bridge_handoff.py:95` asserts `src/beadhive/remote_gateway.py` does not exist | **partly**: by a static anchor lint (below) |
| FN3 a shared-scope fixture reads once per worker, during its first user's setup | 4 tests found only through the closure in R2, including known miss 3 | `rendered_ledger` (session) | **yes**: record the fixture on the stack and propagate through each item's fixture closure |
| FN4 import-time (module-level) reads | 26 lane modules read through an anchored path at import; 10 of them (187 tests) only at import, of which 2 (54 tests) read the checkout (Evidence 6) | `test_compose_volumes.py:27-29` reads `docker-compose.yml` and `docker/Dockerfile` at import | **yes**: v3's narrow import filter plus attribution to the collecting module |
| FN5 reads served from an in-process cache (`linecache`, `functools` caches, module globals) | not measured; 23 `lru_cache`/`cache` uses in `src/beadhive/*.py` | `test_hive_sync_loop.py:516` `inspect.getsource(work_submission)`: no open, because `linecache` was warm | **partly**: the first reader on each worker is recorded. The proposed guard clears `linecache` per test (Classification); product caches stay a residual |
| FN6 host behaviour that is not a read | known miss 4 | git background maintenance in the test's own repo | **no**, and it is out of scope: no marker covers it, and the full lane before main still catches it |
| FN7 environment variables as host data | every test reads ≥ 6 names through autouse fixtures (`BH_TEST_SCHEDULE_TELEMETRY`, `PYTEST_CURRENT_TEST`, `BH_CONFORMANCE_RETRIES`, …); 17,246 read the `BH_*`/`WS_*` scrub set; 6,878 read `HOME` | names only were recorded | not as a marker signal: every test reads env. `hermetic.sh` and the `World` fixtures own it |
| FN8 file I/O inside C or Rust extensions | not measured; expected small, since every checkout read found above went through Python-level file APIs | a compiled extension that calls `open(2)` / `fopen` itself, rather than through CPython's `open` or `os` functions, raises no audit event | **no** in-process; a static backstop can only flag a test that hands a checkout path to such an extension |

Static analysis as a cross-check (module level): static-broad flags 321 lane modules. It finds 163
of the 183 explicit modules and misses 20 (for example `test_config_schema.py` reads
`src/beadhive/templates/config.example.yaml` through a helper, `test_gitauth.py` runs
`git config --file <tmp>` with the checkout as cwd (FP9, so this miss is correct), and
`test_runtime_conformance.py` and `test_validation_memory.py` run a repo
script). Of the 321 flagged modules, 148 show no read: 44 have only a repo path literal used as
test data, 18 a `git` argv on a temp repo plus a literal, and 14 only a `__file__` anchor (mostly
`Path(__file__).parent / "fixtures/…"`). Static analysis therefore flags about twice too many and
still misses 11% of the explicit modules. It works as a backstop, not as the detector.

### 5. Probe side effects seen

- R1: `test_hermetic_fence.py::test_report_drop_zone_outside_checkout_is_writable_inside_fence`
  failed because a nested pytest inherited `PYTEST_ADDOPTS` and the probe tried to write its
  output inside a read-only fence. This is an artefact of the probe, fixed in v2. A guard
  registered through `pytest_plugins` would not leak into a nested run with another rootdir.
- R1: `test_hq_release_artifact.py::test_a_rate_limit_is_transient_and_uses_no_attempt` failed
  once (`{'0.45.0': 1, '0.44.0': 0} != {'0.45.0': 0}`). It passed in R2, and in isolation both with
  and without the probe, so it is not attributed to the hook. It is an order-dependent flake to
  look at separately.
- R2: no failures.

### 6. Import-time reads (R3)

Probe v2 skipped every read with an import-system frame anywhere in the 12 frames above it, to
drop module loading. That also dropped reads made by test-module code that runs at import time,
because that code runs under `exec_module`. v3 looks only at the three direct callers and
attributes a collection-time read to the test module whose code made it. A v3 smoke run confirmed
that it records `test_compose_volumes.py:27-29` (`docker-compose.yml`, `docker/Dockerfile`).

Size, from a static pass over module-level statements of the 740 lane modules (`modlevel.py`,
scratch): 26 modules read through an anchored path constant at import. 16 of them are already in
the R2 sets through runtime reads. **10 modules (187 tests) are not**, and they split three ways:

| What the import reads | Modules | Tests | Where it belongs |
|---|---|---:|---|
| the checkout | `test_compose_volumes.py` (`docker-compose.yml`, `docker/Dockerfile`), `test_herdr_views.py` (`docs/schemas/herdr-view-v1.schema.json`) | 54 | genuine: module `pytestmark` |
| only `tests/fixtures/**` | `test_hq_service_contract.py`, `test_hq_service_evidence_contract.py`, `test_hq_service_renew_contract.py` (`Path(__file__).parent / "fixtures/hq_service_contract"`) | 127 | excluded, as the bead asks |
| a sibling `hq-service` checkout, through `$GIT_WORKSPACE` or an `HQ_*_CORPUS` override, when present | `test_hq_authority_conformance.py`, `test_hq_grant_conformance.py`, `test_hq_heartbeat_conformance.py`, `test_hq_lease_conformance.py`, `test_hq_registration_conformance.py` | 6 | host data outside the checkout: `reads_host` disclosure |

So the import-time gap adds 54 tests in 2 modules to the genuine set, not 187. Round 1's "at most
2,075 tests" added all 187 to the round-1 marker set; it is withdrawn.

## Verdict — **GO** (on the marker as prerequisite 1, with three conditions)

The audit hook finds the tests that read the checkout as data mechanically, in one lane run, for
about 5% of lane wall time. It finds all three of bh-7uaoi's known misses that were data reads
(one only through the fixture closure). Of the 177 modules that genuinely read the checkout,
the regex floor never matched **103**. Of the 29 modules the floor matched with no genuine
checkout read, 24 matched on a pattern alone, 4 have only host reads, a leak or product `git`
with the checkout as cwd (`run.py:425`: `test_doctor.py` 10 tests, `test_mcp_catalog_projection.py`
1), and 1 is a real read the hook missed because `linecache` served it, which the import closure
already covers (FN5). A marker enforced by the hook would replace the floor with a declared,
checked set.

It is not complete on its own, and nothing in-process can be. Child processes (FN1),
`stat`-family calls (FN2), in-process caches (FN5) and file I/O done inside C or Rust extensions
(FN8) are invisible to `sys.addaudithook`. The GO holds only with these three conditions:

1. **Fail-closed spawn rule.** Any `git`, `just`, `bh`, `python -m beadhive` or repo-script spawn
   whose cwd or target is the checkout counts as a checkout read, unless the git call is
   `--global`, `--file` outside the checkout, `--version`, `check-ref-format`, or the external
   `git workspace` command.
2. **Fixture- and import-level attribution.** A shared-scope fixture's reads apply to every item
   in its closure, and a module's import-time reads apply to every item in the module (FN3,
   FN4).
3. **A static backstop for the blind spots.** A test module that anchors on the repository root
   and declares no marker fails a cheap AST check (FN2, part of FN5).

Under these conditions, run on the R2 data before any fix, `enforce` would fail **2,070 tests in
241 modules** (2,246.9 s, 30.5% of summed time): the 1,433 genuine readers, the 93 leak tests,
357 tests whose only checkout contact is a `bh` child started in it, and 187 whose only contact is
product `git` with the checkout as cwd. The last two groups and the leaks are cwd bugs, not data
dependencies, and marking them would put 1,294.9 s (17.6%) of mostly whole-tree scope into the
declared set. So the leak and cwd fixes come before `enforce`, and the initial `reads_repo` list
is the 1,433 genuine readers in 177 modules (Recommendation).

Two limits are part of the verdict. The marker covers checkout data (tree, git directory, git
metadata). Host reads are a hermeticity concern, not an input to selection, because a change
cannot alter the host. Host-behaviour failures such as known miss 4 stay outside any marker, so
the full lane before main stays required. The marker also does not make selection cheap: 853
of the genuine readers (759.2 s, 10.3% of summed time) read code or config as data and would be
selected by every Python change. That trade-off belongs to the molecule's decision bead with S1
and S3.

## Recommendation

Every item below is for the `bh-i6gua` decision bead to accept or reject. This spike files nothing.

### Proposed marker and check

**Declaration**, in `pyproject.toml` `markers`:

- `reads_repo(paths=[...])`: the test's outcome depends on the content of checkout paths
  matching the globs, relative to the repository root. Git state is named with a `git:`
  pseudo-path (`git:index`, `git:HEAD`, `git:objects`). `paths=["**"]` is the honest default for a
  whole-tree scanner.
- `reads_host(kinds=[...])`: disclosure only, with kinds `proc`, `sys`, `etc`, `bh-home`,
  `home` and `git-global`. It never selects anything.
- For fixtures, a small decorator in `tests/harness` (for example
  `@reads_repo_fixture(paths=[...])`) records the declaration on the fixture.
  `pytest_collection_modifyitems` applies the marker to every item whose fixture closure contains
  it. This is how `rendered_ledger`'s users get marked. Import-time reads use a module
  `pytestmark`.

**The guard** is a pytest plugin, `tests/harness/data_read_guard.py`, registered through the root
conftest's `pytest_plugins` (an implementation bead; nothing is added here):

- One `sys.addaudithook` per worker, installed at `pytest_configure`. Audit hooks cannot be
  removed, so the mode is read once from `BH_DATA_READ_GUARD=off|report|enforce`. The default
  is `off`, as for every new feature; the stateful recipe sets `enforce` once the leak and cwd
  fixes have landed and the initial list is marked (Next steps 1).
- Classification as in probe v3: checkout root = `config.rootpath`, git directory =
  `git rev-parse --git-common-dir` (resolved once), reader-frame attribution, the FP1-FP9
  filters, and two exemptions. The first is `tests/fixtures/**` (the bead's scope excludes
  fixtures; how a selector maps a fixture change is a question for S1/S3). The second covers an
  open made by `linecache` (for example under `inspect.getsource`) of the `.py` source of a module
  in the test module's static import closure: its AST imports, followed through checkout modules
  and computed once per test module, so the result does not depend on what else the worker has
  imported. The import closure already selects that test when the file changes (Evidence 2,
  `test_hive_sync_loop.py:516`). Any other `.py` read still counts, so whole-tree source scanners
  that open files themselves stay readers (`test_bd_invocation_seam.py`,
  `test_intake_import_boundaries.py`). The guard clears `linecache` at each test's setup, so the
  first source read in every test reaches the hook (FN5). FP8 is matched by reader site, not by a
  `linecache` or `traceback` frame: a read is FP8 when its innermost checkout frame is the log
  emitter `src/beadhive/log.py:132`, which is how `r4.py` separated it. The probe's own frame
  filter skipped only import machinery, `importlib.metadata`, `pkgutil` and pytest's assertion
  rewriting (`sel8_audit.py:151`), never `linecache`.
- **How it fails.** A `pytest_runtest_makereport` wrapper on the teardown report turns an
  unmarked test that read the checkout into a failure. The message names the first paths and the
  reading `file:line`, for example: `data-read guard: tests/test_x.py::test_y read
  src/beadhive/a.py (tests/test_x.py:42) without @pytest.mark.reads_repo; declare the paths or
  stop reading the checkout`. A marked test that reads outside its globs fails the same way
  ("read outside declared paths"). A module whose import read the checkout without a module
  marker fails at collection. Unmarked host reads and markers that saw no read are summary
  warnings only.
- **Static backstop**, in the architecture-contracts key (it is pure AST and takes seconds): a
  test module whose `Path(__file__)…parents[n]` (or an imported root constant) reaches the
  repository root, and that has no `reads_repo` marker, fails with the anchor's line. The 14
  `Path(__file__).parent / "fixtures"` anchors stay inside `tests/` and do not fire.

**Where it runs.** In every stateful-lane worker, on every run: the full lane at submit and
before main, and any selected run. Changed and new test modules are always selected, so a new
unmarked reader fails on its first run. A product change that makes an existing test start
reading the checkout is caught whenever that test runs, and the full lane before main runs it.
The guard cannot be a separate pass: reads happen only when the test runs. Its cost is the
measured ~5% of lane wall time (O1), almost all of it the dispatch of a Python-level audit
hook. A smaller cost would need a C-level hook, which pure Python does not offer.

**How a selector would use it.** The declared set replaces the floor. Select every
`reads_repo` test whose globs match a changed path, so the 452 `docs/`-only readers are selected
only by `docs/` changes. A changed non-`.py` file under `src/beadhive/**` is handled by
ownership: the tests that cover its owning module (S1). `reads_host` never selects.

### Next steps for the decision bead

1. Take the marker as **GO** for prerequisite 1, with the three conditions in the verdict.
   Implementation order, each step gating the next:
   1. the guard in `report` mode and the static backstop;
   2. the leak and cwd fixes in step 2 below, so that those tests stop touching the checkout;
   3. the initial `reads_repo` list: the 1,433 genuine readers in 177 modules. That is the 183
      appendix modules less the 7 host-only modules (they get `reads_host`) and the 2 FP9
      modules (`test_gitauth.py`, `test_work_backup.py`), plus `test_native_impact_map.py`
      (product-mediated) and `test_compose_volumes.py` and `test_herdr_views.py` (import time,
      module `pytestmark`). `reads_host` disclosure goes on the 34 host-probe modules and the 5
      sibling-corpus conformance modules; it never fails a test;
   4. `enforce` in the stateful recipe, once `report` mode shows no unmarked checkout read.
   Without step 2, `enforce` would fail 637 more tests (2,070 in all, verdict).
2. **Fix the hermeticity leaks and pin the cwd; do not mark them.** The six leak sites in
   Evidence 4 (93 tests, 17 modules): `hive_forward.py:935` (`forward.json`),
   `config_paths.py:504` (`marketplace.json`), `hq_authority_enforce.py:212` (relative `s.json`),
   `store_locator.py:67` (`.beads/metadata.json`), `fence_data.py:810` (`.dolt/noms/manifest`)
   and `hq_control_plane.py:646` (relative `protected`). Then the two cwd groups the spawn rule
   would otherwise fail: product `git` run with no cwd (`run.py:425`; 187 tests in 39 modules
   beyond the other groups, and 71 of the 93 leak tests stay failing until this fix lands too),
   and `bh` / `python -m beadhive` children started in the checkout (357 tests in 20 modules, led
   by `test_work.py`). Each test, or the shared `World` fixture,
   should pin the process cwd and the child's cwd to its temp tree. The guard in `report` mode
   lists exactly these tests, so the fix can be checked against it. Outside the gate,
   `tests/test_plugin_settings.py:32` also makes product code read `~/.beadhive/config.yaml`
   when run unfenced; the fence already hides it.
3. **Weigh the selection value with S1/S3 before building selection on top.** bh-7uaoi's floor
   cost 32% of summed time on its reference run. The genuine set is 12.9% here, but 10.3% (the
   853 code-as-data readers, 759.2 s) would still be selected by every Python change. Globs pay
   off mainly for change classes that avoid `src/**/*.py`: test-only and `docs/`-only changes.
4. Keep the full stateful lane before main, whatever S1/S3 decide (FN6).
5. Separately: `test_hq_release_artifact.py::test_a_rate_limit_is_transient_and_uses_no_attempt`
   failed once (R1) and passed otherwise; it looks order-dependent.

## Appendix — explicit readers by module (R2)

183 modules with at least one explicit reader (test, harness or repo-script code reads the
checkout or host, starts a checkout-targeted git/just/repo-script, or uses a shared fixture that
read the checkout). "What they read" is the per-test category, most tests first; "root" means
root files (`justfile`, `pyproject.toml`, …). Modules reached only through product-mediated or
import-time reads are listed after the table, grouped by what they need.

Nine rows are not on the initial `reads_repo` list: the 7 host-only modules
(`test_bounded_child.py`, `test_cluster_rewind_pool.py`, `test_hq_git_broker.py`,
`test_public_readers.py`, `test_source_descriptors.py`, `test_state_stream_process.py`,
`test_validation_concurrency_proof.py`; they get `reads_host`) and the 2 FP9 modules
(`test_gitauth.py`, `test_work_backup.py`).

| Module (`tests/…`) | Tests that read | Tests in module | What they read (most tests first) | Floor matches |
|---|---:|---:|---|---|
| `test_attest_rust_key.py` | 4 | 14 | scripts, root, docs, src | yes |
| `test_bd_invocation_seam.py` | 1 | 4 | src | yes |
| `test_beadhive_pants_artifacts.py` | 1 | 2 | src | yes |
| `test_beadlog_schemas.py` | 22 | 22 | docs | yes |
| `test_bh.py` | 47 | 106 | tests | no |
| `test_bounded_child.py` | 2 | 6 | `/proc/<pid>` | no |
| `test_brew_bottle.py` | 1 | 32 | crates, root | yes |
| `test_capability_closeout.py` | 3 | 3 | git rev-parse, git cat-file, git ls-tree, docs | yes |
| `test_capability_guard_boundary.py` | 2 | 3 | src, packages | yes |
| `test_capability_module_map.py` | 7 | 7 | git ls-tree, docs, git cat-file, git log | yes |
| `test_channel_toolchain_policy.py` | 1 | 12 | root | no |
| `test_check_attest_catalog.py` | 22 | 23 | root, docs, scripts, src | yes |
| `test_check_generated_evidence.py` | 1 | 9 | root | no |
| `test_check_pants_ownership.py` | 3 | 6 | scripts, docs, root | yes |
| `test_cli_lazy_import.py` | 1 | 4 | src | yes |
| `test_cluster_rewind_pool.py` | 1 | 7 | host other, `/proc/<pid>` | no |
| `test_collection_prefilter.py` | 1 | 15 | tests | no |
| `test_component_licenses.py` | 3 | 7 | root | no |
| `test_config_boundaries.py` | 1 | 7 | src | yes |
| `test_config_dotted.py` | 29 | 33 | tests | no |
| `test_config_observaloop.py` | 6 | 34 | src | no |
| `test_config_offer.py` | 2 | 8 | src | no |
| `test_config_routing.py` | 1 | 42 | src | no |
| `test_config_schema.py` | 2 | 37 | src | no |
| `test_config_schema_generator.py` | 2 | 2 | scripts | no |
| `test_config_validate.py` | 1 | 25 | src | no |
| `test_config_validate_cli.py` | 2 | 19 | src | no |
| `test_config_worktrees.py` | 1 | 53 | src | yes |
| `test_contract_release.py` | 38 | 315 | src | yes |
| `test_contract_release_evidence.py` | 4 | 13 | docs, src | no |
| `test_daemon_live_contract.py` | 3 | 6 | tests, root, tests/fixtures, docs | no |
| `test_daemon_openapi.py` | 1 | 14 | src | no |
| `test_daemon_platform_lifecycle.py` | 3 | 23 | root | no |
| `test_demo_live_ingress_matrix.py` | 1 | 4 | root | no |
| `test_dep_cli.py` | 1 | 23 | src | no |
| `test_dependency_policy.py` | 6 | 6 | root, git ls-files, tests, src | yes |
| `test_devshell_only_deps.py` | 5 | 8 | root, docs | no |
| `test_dispatch_loop_owner.py` | 1 | 13 | src | no |
| `test_docs_role_vocabulary.py` | 9 | 9 | docs, root | no |
| `test_dolt_fix_advisory.py` | 2 | 36 | root, src, docs | yes |
| `test_dolt_globals_watchdog.py` | 4 | 15 | root, docs | no |
| `test_dolt_server_version.py` | 2 | 434 | packages, src | yes |
| `test_enforce_signing.py` | 1 | 15 | src | yes |
| `test_epoch_fence_claim_currentness.py` | 4 | 5 | src, docs, tests | yes |
| `test_fence_data_bootstrap.py` | 1 | 8 | root | no |
| `test_fence_trigger_canary_pin.py` | 6 | 101 | root | no |
| `test_flake_toolchain.py` | 11 | 12 | root, src, docs | no |
| `test_fleet_config_consumers.py` | 2 | 40 | docs | no |
| `test_fleet_reader_guard.py` | 1 | 40 | src, tests/fixtures | yes |
| `test_frame_bridge_factory.py` | 2 | 11 | root | no |
| `test_frame_bridge_handoff.py` | 3 | 5 | root, docs, src | yes |
| `test_frame_release_upgrade_runbook_docs.py` | 3 | 3 | docs | no |
| `test_gateway_contract.py` | 1 | 12 | src, tests/fixtures | no |
| `test_gateway_read.py` | 6 | 33 | src, tests/fixtures | no |
| `test_gitauth.py` | 6 | 14 | git config | no |
| `test_heartbeat_sender.py` | 2 | 58 | tests/fixtures, src | yes |
| `test_herdr_plugin.py` | 11 | 178 | docs | no |
| `test_herdr_presentation.py` | 1 | 12 | src | yes |
| `test_hermetic_fence.py` | 22 | 24 | root, host other, `/proc/<pid>`, scripts | no |
| `test_hitch_plugin.py` | 1 | 93 | src | yes |
| `test_hive_hook_push_main.py` | 8 | 73 | scripts, root, docs | no |
| `test_hive_lifecycle_json.py` | 14 | 23 | docs, src | yes |
| `test_hive_observaloop.py` | 3 | 17 | src | no |
| `test_host.py` | 1 | 13 | src | yes |
| `test_host_daemon.py` | 1 | 21 | root | no |
| `test_host_heartbeat.py` | 1 | 62 | src | no |
| `test_host_runtime_alerts.py` | 10 | 36 | docs | yes |
| `test_host_runtime_freeze.py` | 11 | 11 | tests | no |
| `test_host_runtime_reader.py` | 59 | 227 | docs, src | yes |
| `test_host_runtime_spec.py` | 89 | 93 | docs | no |
| `test_host_runtime_stage.py` | 3 | 86 | crates, src, root | yes |
| `test_host_runtime_verbs.py` | 1 | 27 | src | yes |
| `test_hq_authority_ceiling.py` | 1 | 24 | src | yes |
| `test_hq_git_broker.py` | 1 | 3 | `/proc/<pid>` | yes |
| `test_hq_placement_cli.py` | 1 | 45 | docs | no |
| `test_hq_push.py` | 3 | 23 | docs | no |
| `test_hq_sql_adapter.py` | 1 | 36 | src | no |
| `test_hq_tenure_cache.py` | 1 | 66 | src | yes |
| `test_hub.py` | 1 | 70 | src | yes |
| `test_image_build.py` | 1 | 10 | root | no |
| `test_image_cve_gate.py` | 4 | 4 | runs a repo script or tool in the checkout | no |
| `test_image_licenses.py` | 5 | 7 | runs a repo script or tool in the checkout | no |
| `test_image_release_drift.py` | 6 | 6 | scripts | no |
| `test_import_boundaries.py` | 2 | 25 | src | yes |
| `test_install_md_upgrades.py` | 5 | 5 | root | no |
| `test_intake_import_boundaries.py` | 40 | 41 | src | yes |
| `test_intake_issue_templates.py` | 7 | 7 | root, docs | no |
| `test_local_build.py` | 20 | 22 | scripts | yes |
| `test_local_install.py` | 10 | 23 | scripts, tests | yes |
| `test_localloop.py` | 10 | 134 | src, bh home, scripts | no |
| `test_localloop_runtime_seam.py` | 2 | 30 | src | yes |
| `test_main_gate.py` | 18 | 23 | root, scripts | no |
| `test_mcp_strict_bd_reads.py` | 1 | 11 | packages, src | no |
| `test_mcp_toolchain.py` | 1 | 6 | src | no |
| `test_mcp_work_schedule_resource.py` | 1 | 17 | tests, src | no |
| `test_module_inventory.py` | 17 | 32 | docs, root, git ls-files | yes |
| `test_native_validation_graph.py` | 8 | 8 | root, tests | no |
| `test_operation_catalog.py` | 4 | 13 | docs, src, git ls-files | yes |
| `test_operator_agents.py` | 1 | 15 | docs | no |
| `test_operator_api.py` | 1 | 15 | src | no |
| `test_operator_sse.py` | 1 | 32 | tests/fixtures | no |
| `test_operator_ui_release_docs.py` | 7 | 7 | docs, root | no |
| `test_osv_gate.py` | 10 | 10 | runs a repo script or tool in the checkout | no |
| `test_osv_license_gate.py` | 33 | 37 | runs a repo script or tool in the checkout | no |
| `test_otel.py` | 1 | 79 | root | no |
| `test_otel_lgtm.py` | 8 | 12 | src | no |
| `test_pants_activation.py` | 2 | 9 | root | yes |
| `test_pants_cache.py` | 1 | 13 | docs, root | no |
| `test_pants_foundation.py` | 6 | 6 | root, src | yes |
| `test_pants_routes.py` | 1 | 9 | root | no |
| `test_pants_shadow_evidence.py` | 1 | 5 | docs | no |
| `test_plugin_settings.py` | 9 | 125 | src, tests | no |
| `test_precious.py` | 1 | 15 | src | no |
| `test_private_path_policy.py` | 1 | 14 | src | yes |
| `test_probe_herdr_managed_seats.py` | 2 | 2 | runs a repo script or tool in the checkout | no |
| `test_process_harness_policy.py` | 2 | 12 | tests | yes |
| `test_prune_cadence_assets.py` | 2 | 2 | scripts | no |
| `test_public_readers.py` | 1 | 18 | `/proc/<pid>` | no |
| `test_publish_boundary.py` | 17 | 45 | src | yes |
| `test_push_bump_gate.py` | 6 | 6 | root | no |
| `test_py311_dataclass_defaults.py` | 1 | 8 | packages, src | yes |
| `test_pytest_with_report.py` | 2 | 7 | root | no |
| `test_python_pin.py` | 4 | 4 | root | no |
| `test_readme_install_drift.py` | 6 | 21 | root, docs | no |
| `test_release_recipe_probes.py` | 13 | 13 | root, git rev-parse, src | yes |
| `test_release_shared_origin.py` | 3 | 23 | root, scripts | no |
| `test_release_transaction.py` | 22 | 47 | scripts, root | no |
| `test_release_workflow.py` | 30 | 33 | root, docs, crates, scripts | yes |
| `test_report_channel.py` | 5 | 5 | docs | no |
| `test_report_target.py` | 2 | 9 | docs | no |
| `test_repowise_init_flags.py` | 1 | 3 | src | yes |
| `test_repowise_signal_audit.py` | 2 | 2 | docs | no |
| `test_root_composition_tests.py` | 2 | 9 | packages | yes |
| `test_run_journal.py` | 2 | 9 | docs | no |
| `test_run_journal_contract.py` | 23 | 23 | docs | no |
| `test_runtime_conformance.py` | 18 | 75 | runs a repo script or tool in the checkout | no |
| `test_setup_guide_asset.py` | 9 | 10 | src, tests | yes |
| `test_setup_guide_cli.py` | 1 | 23 | root | no |
| `test_setup_guide_steps.py` | 101 | 106 | src, tests | yes |
| `test_shim_loop_guard.py` | 1 | 6 | crates | yes |
| `test_shim_module_entry.py` | 3 | 11 | crates, root, packages, src | yes |
| `test_source_descriptors.py` | 1 | 9 | `/proc/<pid>` | no |
| `test_state_stream_process.py` | 1 | 9 | `/proc/<pid>` | no |
| `test_stream_contract.py` | 2 | 2 | docs | no |
| `test_stream_operator_contract.py` | 19 | 20 | docs | no |
| `test_structural_closeout.py` | 4 | 4 | docs | no |
| `test_stub_seat.py` | 10 | 13 | runs a repo script or tool in the checkout | no |
| `test_sugar_verbs.py` | 12 | 12 | tests | no |
| `test_suite_hermeticity.py` | 1 | 8 | git rev-parse | no |
| `test_sync_crate_vendor.py` | 4 | 4 | crates | no |
| `test_sync_shim_version.py` | 14 | 14 | scripts | no |
| `test_telemetry_contract.py` | 1 | 61 | docs | no |
| `test_test_impact_selector.py` | 2 | 30 | scripts | yes |
| `test_toolchain_claims.py` | 6 | 6 | scripts, root | no |
| `test_tracker_import_boundaries.py` | 24 | 24 | src | yes |
| `test_transport_composition_roots.py` | 5 | 18 | src, root, shared fixture | yes |
| `test_transport_inventory.py` | 1 | 10 | docs | no |
| `test_validation_concurrency_proof.py` | 1 | 3 | `/proc/<pid>` | no |
| `test_validation_memory.py` | 1 | 40 | runs a repo script or tool in the checkout | no |
| `test_validation_migration.py` | 1 | 23 | src, docs | yes |
| `test_vendored_plugin_extras.py` | 1 | 6 | packages | no |
| `test_wire_release_publish.py` | 10 | 10 | docs, scripts | yes |
| `test_wire_release_stamp.py` | 2 | 10 | docs | no |
| `test_wire_schemas.py` | 96 | 119 | docs, git rev-parse, git cat-file, git show | no |
| `test_work_backup.py` | 6 | 18 | git check-ref-format | no |
| `test_work_merge_boundaries.py` | 7 | 46 | src | yes |
| `test_work_submission_boundaries.py` | 3 | 19 | src | yes |
| `test_worktree_boundaries.py` | 4 | 72 | src | yes |
| `test_xdist_worker_cap.py` | 6 | 11 | root | no |
| `unit/bootstrap/test_tracker_composition.py` | 2 | 39 | src | yes |
| `unit/kernel/operations/test_executor.py` | 1 | 69 | src | yes |
| `unit/modules/config/test_dependency_ledger.py` | 4 | 5 | src, docs, shared fixture | yes |
| `unit/modules/config/test_module_evidence.py` | 2 | 2 | docs | no |
| `unit/modules/config/test_schema_artifacts.py` | 2 | 3 | src, docs | yes |
| `unit/modules/config/test_structural_metrics.py` | 2 | 2 | src, git show, git ls-tree, docs | no |
| `unit/modules/hives/test_hive_independence.py` | 1 | 3 | src | yes |
| `unit/modules/intake/test_intake_independence.py` | 4 | 14 | src | yes |
| `unit/modules/intake/test_intake_milestones.py` | 1 | 38 | src | yes |
| `unit/modules/state/test_state_independence.py` | 1 | 2 | src | yes |
| `unit/modules/tracker/test_tracker_contracts.py` | 2 | 28 | src | yes |
| `unit/modules/work/test_work_independence.py` | 1 | 2 | src | yes |
| `unit/test_intake_state_facade.py` | 1 | 30 | src | no |
| `unit/testing/test_impact_conformance_kit.py` | 1 | 32 | src | yes |

Modules with no explicit reader, by what they need:

- **join the `reads_repo` list (3):** `test_native_impact_map.py` (17 tests; the product's
  `adapters/impact_paths.py:351-374` reads `pyproject.toml` and every `packages/*/pyproject.toml`),
  `test_compose_volumes.py` (10 tests, import time) and `test_herdr_views.py` (44 tests, import
  time).
- **fix, do not mark: leak only (11 modules with product checkout reads, plus 1 with only a
  git-directory read):** `test_cli.py`, `test_doctor.py`, `test_doctor_channels.py`,
  `test_engine.py`, `test_frame_eligibility.py`, `test_hq_authority_expiry.py`,
  `test_machine_json.py`, `test_mcp_doctor_resource.py`, `test_service_extraction.py`,
  `test_setup.py`, `test_setup_manifest.py`; and `test_guard_primary_epoch.py` (git directory).
  Round 1 listed these as 16 product-checkout and 3 git-directory modules; the other 5 of those 16
  are `test_native_impact_map.py` (genuine, above) and 4 noise-only modules below. The leak
  sites and the 5 leak modules that also have explicit readers are in Evidence 4. 10 of these 12
  modules (all but `test_frame_eligibility.py` and `test_hq_authority_expiry.py`) also need the
  `run.py:425` cwd fix before they leave the enforce-failing set.
- **no action: product noise only (4):** `test_hq_why.py` (`pkgutil.iter_modules`, FP3),
  `test_host_beads.py`, `test_host_daemon_runtime.py` and `test_intake_discovery_timer.py`
  (log formatting at `log.py:132`, FP8).
- **`reads_host` disclosure: host probes (34):** `test_always_run.py`,
  `test_attestation_provider.py`, `test_bd_create_json.py`, `test_bd_write_fence_paths.py`,
  `test_check_verify_env.py`, `test_cli.py`,
  `test_config_literal_range.py`, `test_converge.py`, `test_deep_nested_paths.py`, `test_doctor.py`,
  `test_doctor_channels.py`, `test_host_beads.py`, `test_hq_authority_enforce.py`,
  `test_machine_json.py`, `test_mcp.py`, `test_mcp_call_every_tool.py`,
  `test_mcp_catalog_projection.py`, `test_mcp_doctor_resource.py`, `test_mcp_notify.py`,
  `test_mcp_resources.py`, `test_post_fix_check.py`, `test_sync_remote.py`, `test_triage_store.py`,
  `test_validation_admission.py`, `test_verdict_read_repair.py`, `test_work.py`,
  `test_work_local_lock.py`, `test_work_merge_milestones.py`, `test_work_pairing.py`,
  `test_work_shared_land.py`, `test_work_staging.py`, `test_work_submit_pr.py`,
  `test_work_top_level_composition.py`, `test_worktree_local_reclaim.py` (mostly
  `validation_memory.py`; `test_worktree_local_reclaim.py` reads `/proc/<pid>`).
