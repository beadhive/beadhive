# Spike `bh-q442v` — can a free GitHub-hosted runner run the attest keys, fenced?

**Bead:** `bh-q442v` · **Seat:** `dev/ghaprobe` · **Type:** research-only (no product code)
**Feeds decision on:** `bh-9isos` (DECISION: remote attest-key offload), under epic `bh-wjscr`.
The next spike, `bh-dv4eo` (round trip and per-key walls), builds on the workflow and the walls
recorded here.

Results are **advisory**. The Verdict below is this spike's finding on runner *capability* only.
It is not the epic's GO/NO-GO, which belongs to `bh-9isos`.

## Question

Can a free GitHub-hosted runner (`ubuntu-24.04`; `ubuntu-24.04-arm` checked too) run every attest
key — the partition of `just check-all-native` — with the coverage the key gets on the factory,
inside `scripts/hermetic.sh`'s bubblewrap fence? Specifically:

1. **Fence.** Does `bwrap --unshare-all` work on the image? Is
   `kernel.apparmor_restrict_unprivileged_userns=1` set, and does `sudo sysctl` or an AppArmor
   profile for `bwrap` fix it? What is the *actual* fence state per key?
2. **Toolchain.** Can `bd` and `dolt` (and `uv`, `just`, and the rest) be installed pinned, with
   checksums? Is Pants needed by the native keys?
3. **Resources.** Do disk, RAM and the stateful lane's scratch fit the runner?
4. **Coverage.** Per key: pass, fail, skip or vacuous? Where the runner's result differs from the
   factory's, why?

What this spike does **not** ask:

- Whether remote walls are competitive with local ones, with caching or sharding. That is
  `bh-dv4eo`; the walls here are single cold runs, recorded for it.
- Whether a remote verdict can count as an attestation (`bh-qpxui`, `bh-buazy`), or how Gitea
  `act_runner` compares (`bh-uf4cd`).
- It changes no product code, no tests and no workflow on `main`.

**The key count is 11, not 9.** The epic text lists 9 keys. The justfile now partitions
`check-all-native` into 11 `attest-*` recipes (`justfile:194-246`, `justfile:342`): the 9 named in
the epic plus `hq-storage` and `rust`. `check-all-native` discovers them from the recipe list
(`justfile:170-189`), so all 11 were probed.

## Method

**Throwaway workflow on a scratch branch.** Everything the runner executes is kept in
[`artifacts/bh-q442v/`](artifacts/bh-q442v/):

| File | Role |
|---|---|
| `gha-probe.yaml` | the workflow: a `fence` matrix (2 images × 3 mechanisms) and a `key` matrix (11 keys + 1 pseudo-key on x86_64; `unit` and `integration` on arm64), `fail-fast: false` |
| `install_toolchain.py` | installs the pinned toolchain into `/usr/local/bin`, verifying each sha256 |
| `pin_git.py` | builds git 2.55.0 from the kernel.org tarball (sha256-pinned) |
| `fence.py` | probes the fence, applies one mechanism, then proves the fence from inside it |
| `run_key.py` | runs `just attest-<key>` timed, with a JUnit drop zone and a memory/disk sampler |
| `summarize_junit.py` | folds the JUnit reports into pass / fail / vacuous |

The four probes are bash scripts carried in Python files: each `.py` runs its bash body
unchanged with `bash -c`. The reason is the tree's path-ownership map, which every tracked file
must satisfy (`scripts/check_native_impact_map.py`, run by `just generated-evidence-check` and
the `architecture-contracts` key). Its fleet selectors own `docs/spikes/*.py` and
`docs/spikes/*.yaml`, but not `*.sh` or `*.yml`, and adding a selector is a fleet config
change. Runs 1-7 ran the probes as plain `.sh` files with `gha-probe.yml`; run 7's bodies equal
the final ones except for how `run_key` finds its own directory (`$0`, not `BASH_SOURCE`). Run 8
ran this final layout over the full matrix (E10).

The branch `spike/gha-probe` was built as `origin/main` (`625ed188b`, the v0.47.0 release) plus
one commit per iteration. Each commit holds the artifact directory and a copy of the workflow
at `.github/workflows/gha-probe.yml`. The branch is based on `origin/main` rather than local
`main` because local `main` is 4 commits ahead and unreleased (it is held until the next
release). Those 4 commits change only test hermeticity markers and an allowlist loader, not the
key recipes or the toolchain. Iterations add commits; nothing was force-pushed. The bead branch
carries no `.github/` file.

The workflow has `permissions: contents: read`, uses no repo secrets, checks out with
`persist-credentials: false`, and runs on GitHub-hosted runners only. Nothing in its logs comes
from the factory.

**Toolchain pins.** Every binary is fetched by version and checked against a sha256 before it is
installed. The pins come from the repo where it declares one, and from the factory otherwise:

| Tool | Pinned | Source of the pin and the digest |
|---|---|---|
| `bd` | 1.3.4 (`7ef2fd05e`) | `flake.nix` `beadsReleaseAssets`: the SRI digests decoded to hex equal upstream `checksums.txt` |
| `dolt` | 2.7.7 | `flake.nix` `doltReleaseAssets`: equal to the GitHub release asset digests |
| `uv` | 0.12.1 | the factory's version (`.mise.toml` says `latest`); upstream `.sha256` |
| `just` | 1.54.0 | the `.mise.toml` pin (the factory runs 1.57.0); upstream `SHA256SUMS` |
| `osv-scanner` | 2.3.3 | the factory's version; upstream `osv-scanner_SHA256SUMS` |
| `markdownlint-cli2` | 0.23.2 | the factory's version; npm registry integrity |
| `cargo-deny` | 0.22.2 | the `.mise.toml` pin (`rust` key only); upstream `.sha256` |
| `git` | 2.55.0 | the factory's version; kernel.org `sha256sums.asc` |
| `bubblewrap` | 0.9.0-1ubuntu0.3 | the Ubuntu 24.04 archive (signed apt) |
| Rust | 1.97.1 + nightly-2026-08-01 rustfmt | `rust-toolchain.toml` and `rustfmt-nightly.toml`, through the image's `rustup` |
| Python | 3.12.3 | the image's `/usr/bin/python3.12`, chosen by `uv` from `.python-version` |

`install_toolchain.py` also places the `scie-pants` 0.13.2 launcher binary (the `.mise.toml`
pin, upstream `.sha256`), which is never executed. That is a **probe-only workaround** for a
Pants collection error, not part of the recommended toolchain: Pants is being deprecated and is
out of scope here (E7).

**Fence.** `fence.py <mechanism>` installs `bubblewrap`, runs a raw
`bwrap --ro-bind / / --unshare-all true` before and after the mechanism, then runs
`scripts/hermetic.sh` itself. A run counts as **fenced** only if all of these hold inside the
fence: `BH_HERMETIC_FENCE=1`, a marker planted in the host `$HOME` is invisible, the checkout's
`.git` is read-only, and `curl https://github.com` fails. The mechanisms are `none`, `sysctl`
(`sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0`) and `apparmor` (a profile
granting `userns` to `/usr/bin/bwrap`, with the sysctl left at 1). The key jobs use `sysctl`.

**Key runs.** `run_key.py` runs the same command `check-all-native` loops over,
`just attest-<key>`, with:

- `BH_GRANT_CPUS=$(nproc)` (4), as a broker grant sized to the host would set it;
- `BH_TEST_REPORT_DIR` set for JUnit, as the local validation run root sets it
  (`src/beadhive/validation_run_root.py:126`);
- `TMPDIR` on `/tmp`, outside `$HOME` (see E5);
- `BH_TEST_TIMEOUT_SECONDS=10800`, the watchdog limit only;
- the factory's key environment. `GITHUB_ACTIONS` and `CI` are removed: the factory sets
  neither, and the broker's key allow-list drops `GITHUB_ACTIONS`
  (`src/beadhive/validation_reservations.py:144-147`; `CI` is on that list, so removing it
  matches the factory rather than the list). `NO_COLOR=1` and `OTEL_SDK_DISABLED=true` are set,
  as `beadhive.validation_key_runner.key_environ` sets them
  (`src/beadhive/validation_key_runner.py:105-119`). Run 2 kept the raw runner environment for
  comparison (E5a).

The wall is the `just attest-<key>` command alone. Setup (toolchain, git build, `uv sync`, fence)
is reported separately (E8). A pytest key is **vacuous** when it produced no JUnit cases or
skipped every case (`summarize_junit.py:verdict`). The skip reasons are read to tell an
environment skip from an opt-in skip that also happens on the factory (E6).

**Pseudo-key.** `architecture-contracts-residual` runs the 19 `architecture-structural-check`
leaves other than `check_native_impact_map.py`, so that one host-config dependency (E5c) does not
hide the other checks.

**Iterations.** Each push started one run; later pushes fixed the probe, not the product.

| # | Run | What changed |
|---|---|---|
| 1 | [49019850360](https://github.com/beadhive/beadhive/actions/runs/49019850360) | first run; the fence jobs completed; the key jobs died on a SIGPIPE in the probe's version report |
| 2 | [49020042613](https://github.com/beadhive/beadhive/actions/runs/49020042613) | raw runner environment (`GITHUB_ACTIONS=true`) |
| 3 | [49020777646](https://github.com/beadhive/beadhive/actions/runs/49020777646) | local key environment; warm `hatchling`; residual pseudo-key |
| 4 | [49021210230](https://github.com/beadhive/beadhive/actions/runs/49021210230) | one `UV_CACHE_DIR` for the job |
| 5 | [49022335917](https://github.com/beadhive/beadhive/actions/runs/49022335917) | `scie-pants` launcher placed (probe-only, E7); `TMPDIR=/var/tmp` (read-only inside the fence, so pytest aborted) |
| 6 | [49022778859](https://github.com/beadhive/beadhive/actions/runs/49022778859) | `TMPDIR=/tmp` |
| 7 | [49022910832](https://github.com/beadhive/beadhive/actions/runs/49022910832) | git 2.55.0 pinned: **the reference run** |
| 8 | [49027657912](https://github.com/beadhive/beadhive/actions/runs/49027657912) | the final artifact layout (`.py` carriers, `gha-probe.yaml`); same bodies, full matrix (E10) |

## Evidence

All job ids below are in the run named; every job's full log, JUnit reports, memory/disk samples
and result JSON are in its uploaded artifact `probe-<key>-<image>` (14-day retention).

### E1. The runner

| | `ubuntu-24.04` (x86_64) | `ubuntu-24.04-arm` (arm64) |
|---|---|---|
| Image | Ubuntu 24.04.5 LTS, kernel 7.0.0-10xx-azure or -aws | Ubuntu 24.04.5 LTS, kernel 7.0.0-1020-azure |
| vCPU | 4 (`nproc`) | 4 |
| CPU model | varies per job: AMD EPYC 7763 / 9V45 / 9V74, Intel Xeon 6973P-C / 6975P-C | Neoverse-N2 / Neoverse-V3 |
| RAM | 15701 MiB, swap 3071 MiB | 15941 MiB |
| Disk `/` | 145 G, 84-88 G free at job start | 145 G, 105-106 G free |
| `/tmp` | on `/`, not a tmpfs (`findmnt /tmp` prints nothing) | same |
| Peak during a key | stateful 4.4 GiB RAM used, +2.7 GiB disk; integration 4.0 GiB | integration 3.9 GiB |

The "14 GB disk" planning figure is stale: the images now give 145 G with more than 80 G free.
Neither RAM nor disk came close to a limit. The stateful lane's scratch went to disk under
`/tmp` (E5e), not to a RAM tmpfs. **The CPU model varies from job to job**, so the same key's
wall varies too. Stateful took 676 s on a Xeon 6975P-C (run 3), 733 s on a Xeon 6973P-C (run 6),
810-847 s on an EPYC 9V74 (runs 2 and 4) and 1056-1068 s on an EPYC 7763 (runs 7 and 8).

### E2. The fence

Fence probe results, identical in all 8 runs (48 `fence` jobs):

| Image | Mechanism | Raw `bwrap --unshare-all` before → after | `hermetic.sh` probe | State |
|---|---|---|---|---|
| x86_64 | none | rc 1 → rc 1 | rc 1 | **unfenced** (the key cannot run) |
| x86_64 | sysctl | rc 1 → rc 0 | rc 0, all four checks hold | **fenced** |
| x86_64 | apparmor | rc 1 → rc 0 | rc 0, all four checks hold | **fenced** |
| arm64 | none | rc 1 → rc 1 | rc 1 | **unfenced** |
| arm64 | sysctl | rc 1 → rc 0 | rc 0, all four checks hold | **fenced** |
| arm64 | apparmor | rc 1 → rc 0 | rc 0, all four checks hold | **fenced** |

- `bwrap` is **not preinstalled** on either image. `apt-get install bubblewrap` gives 0.9.0
  (`0.9.0-1ubuntu0.3`); the factory runs 0.11.2.
- `kernel.apparmor_restrict_unprivileged_userns` is **1** on both images. The image ships no
  AppArmor profile naming `bwrap`.
- Without a mechanism, `bwrap` fails with `loopback: Failed RTM_NEWADDR: Operation not permitted`.
  `hermetic.sh` then exits 1, so a key fails **loudly**. It does not degrade to unfenced: that
  silent path is taken only when `bwrap` is missing from `PATH` (`scripts/hermetic.sh:54-69`).
- Both mechanisms work on both images. `sysctl` is one line and needs the runner's passwordless
  `sudo`. `apparmor` leaves the global restriction on and opens only `/usr/bin/bwrap`.
  Either is an interim enabler for today's bwrap fence, which is due to be retired in favour of
  container isolation (Recommendation, item 1).
- Every key job log examined (54 logs from runs 3, 4, 6, 7 and 8) shows `FENCE_STATE=fenced` from
  its "enable the fence" step: `BH_HERMETIC_FENCE=1`, an invisible host `$HOME` marker, a
  read-only `.git` and a closed network. None contains `running UNFENCED` or
  `hermetic: DISABLED`; `run_key.py` counts both strings and would report the key unfenced.

### E3. Toolchain on the runner

Pinned installs (Method) verified their digests on every job; the toolchain report is printed in
each key job's "install pinned toolchain" step. Versions that differ from the factory:

| Tool | Runner | Factory | Matters? |
|---|---|---|---|
| `git` | 2.56.1 in the image; 2.55.0 after `pin_git.py` | 2.55.0 | **yes**, see E5d |
| `jq` | 1.7 (`/usr/bin/jq`) | 1.8.2 | no failure traced to the version; its location matters (E5f) |
| `node` | 22.23.5 | 24.18.1 | no (the docs key passes) |
| `bwrap` | 0.9.0 | 0.11.2 | no (the fence holds) |
| `just` | 1.54.0 (repo pin) | 1.57.0 | no |
| OpenSSH | the Ubuntu 24.04 package (older) | 10.0p2 | **yes**, see E5f |
| Python | 3.12.3 | 3.12.13 | no failure traced to it |

`bd` 1.3.4 (`7ef2fd05e`), `dolt` 2.7.7, `uv` 0.12.1, `osv-scanner` 2.3.3 and `markdownlint-cli2`
0.23.2 match the factory exactly. On arm64 the same pinned assets installed and ran (`bd`, `dolt`
and the rest from their `linux_arm64` / `aarch64` archives).

**The hint that `bd` is a HEAD build is stale.** The Brewfile now installs Homebrew's stable
release and says so (`Brewfile`, the `beads` comment, bh-zl3br); the factory runs the 1.3.4
release (`bd version 1.3.4 (7ef2fd05e)`), and `flake.nix` pins exactly that asset by digest.

### E4. Per key: the reference run (run 7) and the history

Reference: run 7 ([49022910832](https://github.com/beadhive/beadhive/actions/runs/49022910832)),
x86_64 unless marked, local key environment, git 2.55.0, fence by `sysctl`. "Local" is the wall
the epic records from the 10-05 land gate (`d3bc26ac`; 16 workers for stateful and
root-composition, 24 for integration on the factory); the runner used 4. The epic's "9.6k
tests" for stateful is stale too: this tree collects 19996.

| Key | Result | Fence | Wall s (local) | Tests: pass / fail / skip | Job |
|---|---|---|---|---|---|
| `docs` | **pass** | none needed (no fenced leg) | 6 (21) | n/a | 150788544889 |
| `unit` | **pass** | none needed | 2 (14) | n/a | 150788544896 |
| `unit` arm64 | **pass** | none needed | 3 | n/a | 150788545075 |
| `stateful` | **fail**: 8 host-coupled tests (E5f) | fenced (sysctl) | 1056 (543) | 19880 / 8 / 108 of 19996 | 150788544823 |
| `root-composition` | **fail**: 2 tests assume ≥ 12-16 host CPUs (E5g) | fenced (sysctl) | 172 (88) | 2485 / 2 / 9 of 2496 | 150788544856 |
| `integration` | **pass** | fenced (sysctl) | 2263 (260) | 646 / 0 / 5 of 651 | 150788544969 |
| `integration` arm64 | **pass** | fenced (sysctl) | 1653 | 646 / 0 / 5 of 651 | 150788544956 |
| `architecture-contracts` | **fail**: needs host config (E5c) | none needed | 28 (59) | n/a | 150788544727 |
| `architecture-contracts-residual` | **pass** (19 of 20 checks) | none needed | 23 | n/a | 150788545028 |
| `packages` | **pass** | fenced (sysctl) | 40 (49) | 2308 / 0 / 45 of 2353 | 150788544970 |
| `bd-cli` | **pass** | fenced (sysctl) | 37 (51) | 86 / 0 / 0 of 86 | 150788544877 |
| `hq-storage` | **pass** | fenced (sysctl) | 15 (n/a) | 268 / 0 / 5 of 273 | 150788544982 |
| `rust` | **pass** | none needed | 48 (n/a) | n/a (cargo test) | 150788544941 |
| `demos` | **pass** (both demos, exit 0) | fenced (sysctl) | 65 (180) | n/a (scripts) | 150788544918 |
| Pants-dependent tests (`tests/test_beadhive_pants_artifacts.py`, in `stateful` and `integration`) | **Pants: being deprecated, out of scope** (E7) | n/a | n/a | collected with the probe-only launcher present; not a gap to fix | n/a |

No key was **vacuous**: every pytest key ran thousands or hundreds of cases (bd-cli 86), and no
key skipped more than 2% (E6). "None needed" means the key has no `hermetic.sh` leg on the
factory either: `docs`, `unit`, `architecture-contracts` and `rust` run unfenced by design
(`justfile:194-199`, `justfile:220-222`, `justfile:246-280`).

How the failures moved across iterations (x86_64; failures + collection errors):

| Key | Run 2 raw env | Run 3 | Run 4 | Run 6 | Run 7 |
|---|---|---|---|---|---|
| `stateful` | 69 + 1 | 25 + 1 | 11 + 1 | 11 + 0 | **8 + 0** |
| `root-composition` | 7 | 2 | 2 | 2 | **2** |
| `integration` | 2 + 96 | 1 + 96 | 1 + 94 | 1 + 0 | **pass** |
| `packages` | rc 1 at sync | rc 1 at sync | **pass** | pass | pass |
| `demos` | rc 1 | **pass** | pass | pass | pass |
| `architecture-contracts` | rc 1 | rc 1 | rc 1 | rc 1 | rc 1 |

Collection errors are counted per file. In runs 2-4, stateful's `+ 1` and one of integration's
errors is the Pants file `tests/test_beadhive_pants_artifacts.py` (pytest prints it once per
xdist worker, so its summary says 4). That one is out of scope (E7). Of integration's other
errors, 93 are the `Git broker failed to start` socket-path errors of E5e, in every one of
runs 2-4. Runs 2 and 3 had 2 more, in `tests/test_frame_release_upgrade_cli_int.py`: `hatchling`
was not in the cold uv cache (E5b).

### E5. Why the runner differs from the factory

Each cause below was seen in a log and then removed by a probe change, except where marked
**open**.

**E5a.** **`GITHUB_ACTIONS=true` breaks about 50 CLI tests.** Typer forces a Rich terminal when
`GITHUB_ACTIONS`, `FORCE_COLOR` or `PY_COLORS` is set (`typer/rich_utils.py:78-84`, typer
0.26.8). `--help` output then carries ANSI codes and options are split by styling, so
substring assertions such as `'--apply' in text` fail. Run 2 (raw environment): stateful 69
failures, root-composition 7, `demo-live-ingress` failed with `installed loop lacks feature`
(`scripts/demo_live_ingress_matrix.py:423-425`). Removing `GITHUB_ACTIONS` and `CI` from the
key's environment (the factory sets neither) cleared every one of them (run 3).
*Root cause:* the key inherits the host's environment. `scripts/hermetic.sh` scrubs only
`BH_VALIDATION_FAIL_FAST` (`scripts/hermetic.sh:47`), and the broker's allow-list
(`src/beadhive/validation_reservations.py:144-147`) applies only when a key runs through the
broker, not to a bare `just attest-<key>`.

**E5b.** **The fenced offline syncs see a cold uv cache.** `hermetic.sh` rebinds the uv cache
that `beadhive.cache_locality` selects. On a runner the managed durable cache
`~/.cache/beadhive/frameworks/uv` is on the same device as `.venv`, so it wins
(`src/beadhive/cache_locality.py:377-395`), and on a fresh host it is empty. On the factory
the two are on different devices and the warm native `~/.cache/uv` is used. So
`uv sync --offline` (packages key) and `uv build --offline` (11 `test_local_build.py` tests and
2 wheel tests) failed: `hatchling was not found in the cache`. Pinning `UV_CACHE_DIR` for the
whole job (run 4) fixed all of them. `packages/_template` also needs its build requirement
warmed explicitly, because it is outside `uv sync --all-packages`.
*Root cause:* the cache choice is by device (`cache_locality.py:383`), not by warmth, so an
empty managed cache beats a warm one on a single-disk host.

**E5c.** **`architecture-contracts` reads live host config.** **Fixed** (bh-dyl0ba, after this record).
`scripts/check_native_impact_map.py:135-140` calls `config.load()` and
`registry.current_hive()`. On a runner the first raises
`FileNotFoundError: bh config not found at /home/runner/.beadhive/config.yaml`. A scratch
`bh config init` gets past that but then reports `no managed hive for cwd` (reproduced
locally under a scratch `BH_HOME`). Even with a hive registered, the check compares the
justfile keys with the fleet's live `work.attest.keys` catalog and fails closed on an empty
one (`scripts/check_attest_catalog.py:102-111`). The verdict therefore depends on operator
config, not only on the tree. The other 19 leaves pass on the runner
(`architecture-contracts-residual`).
*Root cause:* `check_native_impact_map.py:136-137` reads the operator's live config and hive
registry instead of an input that is part of the tree.
*Fixed after this record* (bh-dyl0ba, `26a49ca94`; bh-phbv8n, `41a7c4ff7`, `fada74567`; verified in
bh-whwszb): the check reads the committed snapshot `docs/design/attest-catalog-snapshot-v1.json`
and compares it with the tracked catalog only. `scripts/generate_attest_catalog_snapshot.py`
(`--write`, `--compare-live`) is the one live-config reader, and no attest key runs it.
`just attest-architecture-contracts` gives the same result with an empty `BH_HOME` and no
registered hive as with the factory's config, and the GitHub lane's `architecture-contracts`
job is green (run 49403431752, 2026-12-14).

**E5d.** **The oracle corpus pins the host's git version.** With the image's git 2.56.1,
`test_every_case_records_the_tool_versions_it_was_recorded_with` (stateful) and
`test_the_whole_corpus_replays_at_100_percent_against_the_python_payload` (integration, 63
cases) refused: `tool versions changed since the recording ... this is a host upgrade, not
Python drift: re-record the corpus`. Building git 2.55.0 (run 7) cleared both.
*Root cause:* every corpus case records the first line of `bd --version` and `git --version`
(`tests/harness/oracle_corpus.py:103`) and refuses any difference (`:450-456`), so the corpus
replays only on a host with the recording host's exact git.

**E5e.** **`TMPDIR` placement.**

- Under `$HOME` (`RUNNER_TEMP` is `/home/runner/work/_temp`):
  `test_internal_default_derives_from_bh_home_not_tilde` fails because its `tmp_path` is
  under `$HOME`. *Root cause:* the test asserts its scratch `BH_HOME` is not under
  `Path.home()` (`tests/test_workspace_root.py:97`), which holds only when `TMPDIR` is outside
  `$HOME`.
- Deep paths overflow the 108-byte `AF_UNIX` socket path. The git broker socket
  `.../signed-hq0/live/broker/git.sock` came to 123 bytes, so 93 HQ authority integration
  tests errored with `Git broker failed to start` (runs 2-4,
  `tests/test_hq_authority_backend.py:238`). Under `/tmp/bh-q442v-tmp` it is 104 bytes, and
  run 6 cleared them. *Root cause:* the socket is built under pytest's tmp tree,
  `$TMPDIR/bh-hermetic-XXXXXX/pytest-of-<user>/pytest-N/...` (`scripts/hermetic.sh:70`), plus
  `live/broker/git.sock` (`tests/test_hq_authority_backend.py:137`, `:177-180`), with no
  length check. The factory's runs stay under 108 bytes; on the runner, with its user name and
  this test layout, any `TMPDIR` longer than 21 bytes does not.
- `/var/tmp` is read-only inside the fence, so the test watchdog could not create its
  diagnostics directory (run 5, `tests/harness/watchdog_diagnostics.py:50`, EROFS).
- `/tmp` on the runner is disk, so placing scratch there costs no RAM.

**E5f.** **Host-coupled stateful tests.** Tests 1-8 below stay red in run 7 and run 8;
the last bullet is intermittent. **Open**: each needs a test change (or the factory's host
shape). Every one of the 8 is attributed below, from its JUnit message in run 7 and the code.

- **Tests 1-2.** `tests/test_osv_license_gate.py::test_missing_jq_is_fatal_in_both_modes[enforce]`
  and `[warn]`: `assert 0 == 127`, the gate found jq. *Root cause:* the helper hides jq by
  setting `PATH` to `<stub>:/usr/bin:/bin` (`tests/test_osv_license_gate.py:214-226`). The
  image ships jq as `/usr/bin/jq`, so `command -v jq` (`scripts/osv-license-gate.sh:64`) still
  finds it. The factory's jq is in `~/.local/bin`, off that `PATH`.
- **Test 3.** `tests/unit/modules/config/test_document_validation.py::test_signer_parser_covers_installed_openssh_key_algorithms`:
  extra items `ssh-dss` and `ssh-dss-cert-v01@openssh.com`. *Root cause:* the test asserts
  that the host's `ssh -Q key` is a subset of the parser's `_KEY_TYPES`
  (`tests/unit/modules/config/test_document_validation.py:408-414`), and `_KEY_TYPES`
  (`src/beadhive/signer_policy.py:32-43`) has no DSA type. The image's OpenSSH (the Ubuntu
  24.04 package) still lists DSA; the factory's 10.0p2 dropped it.
- **Tests 4-5.** `tests/test_doctor.py::test_doctor_names_a_required_dep_that_is_not_on_path`
  (`assert 2 == 1`) and `::test_doctor_distinguishes_a_path_problem_from_a_missing_install`
  (`too many values to unpack`): the runner reports `git-workspace` missing as well as the
  hidden `bd`. *Root cause:* both tests hide only `bd` and pass every other name to the real
  `shutil.which` (`tests/test_doctor.py:2762`, `:2783`), while doctor checks every
  always-required dep (`src/beadhive/doctor.py:3428`), and `git-workspace` is one
  (`src/beadhive/deps.py:303-308`).
- **Tests 6-7.** `tests/test_herdr_plugin.py::test_spawn_watch_and_reap_success_emit_json_dispositions`
  (a verb exits 1, `:1900`) and
  `::test_collapsed_batch_spawn_ps_dispatch_and_cleanup_keep_child_identity_and_session`
  (`ps` lists no agent, `IndexError` at `:3696`). *Root cause, read from the code and not
  reproduced in a run with `herdr` hidden:* `spawn`, `ps` and `watch` refuse when
  `shutil.which("herdr")` finds nothing (`src/beadhive/integrations/herdr/application_services.py:918-923`,
  gates at `:2955`, `:3821`, `:4535`). These two tests stub `server_up` and the command
  runner but not `shutil.which`, unlike their neighbours (`tests/test_herdr_plugin.py:43`
  and others). The factory has a `herdr` binary on `PATH`; the runner has none.
- **Test 8.** `tests/test_hq_api_e2e.py::test_a_frame_with_no_hq_sql_runs_its_whole_life_through_hq_service`:
  `host init` exits 1 with `HqDeadline('deadline spent before the request')` (`:248`).
  *Root cause, read from the code and not reproduced:* the test freezes the adapter's
  monotonic clock at `MONO = 1000.0` (`tests/test_hq_api_e2e.py:68`, `:210-211`) but not
  `hq_control_plane`'s. The write deadline is the real `time.monotonic()` plus
  `API_DEADLINE_S = 15.0` (`src/beadhive/hq_control_plane.py:3862`, `:3563`), and the adapter
  compares it with the frozen 1000.0 (`src/beadhive/hq_service_adapter.py:248-250`). On
  Linux, `time.monotonic()` counts from boot, so the test fails on any host up for less than
  about 985 s. A runner VM is minutes old; the factory has been up since 2026-10-05. This is
  a host-uptime dependency, not a slow CPU, and it falls under the no-timing-dependent-tests
  rule (bh-91j1j).
- Intermittent, not one of the 8:
  `test_work.py::test_leaf_landed_on_main_proof_refuses_broken_provenance[nonancestor]`
  failed in runs 3 and 6 and passed in runs 4, 7 and 8. Not attributed: no run captured a
  cause.

*Fixed after this record (note, 2026-12-15).* Tests 1-8 were already fixed in the tree when
bh-x37bgk and bh-5claop checked them on 2026-12-14: tests 1-2 and 4-5 by `ddd1c7801`
(bh-zrvral), test 3 by `7a98360c2` (bh-sesnwe; signer policy unchanged), and tests 6-8 by
`bd4f69e74` (bh-rbvkgv). bh-x37bgk ran the files for rows 8-11 (568 tests) with no jq in
`/usr/bin`, no `git-workspace` and no `herdr` on `PATH`, and none of those tests failed.
bh-5claop ran the `HqDeadline` test with a frozen monotonic clock of 1000.0, 0.5 and 1000000.0,
and it passed each time. All four `stateful` shards were green on GHA run 49425373032.

**E5g.** **Two root-composition tests assume a big host.** **Open.**
`test_validation_broker_engine.py::test_an_uncapped_host_lets_the_hive_pick_its_budget`
(`:407-413`) and `::test_hive_engine_and_budget_apply_only_to_that_hive` (`:330-345`) expect a
CPU budget of 16 and 12 and get 4.0: the budget is capped at the real `os.cpu_count()`. The
second test injects `cpu_count=lambda: 32` into its probe, but the cap does not go through
that port. Both fail on any host with fewer than 12 or 16 CPUs.
*Root cause:* `resolve_broker` caps a hive's CPU budget at `cpu_count()`, which defaults to
`os.cpu_count` (`src/beadhive/validation_broker_engine.py:108`, `:146-150`). The first test
calls it without a `cpu_count`, and `local_engine` calls it without passing its probe's
(`:341`).

*Fixed after this record (note, 2026-12-15).* From `ddd1c7801` (bh-zrvral, 2026-12-12) on, the tests
patched the default to 16 CPUs. That hid the row in the tests but did not fix the engine. bh-8sohkz
(`4305a611a`, landed `890cb48d7`, 2026-12-14) passes `cpu_count` through `select_engine`,
`local_engine` and `describe_broker` to `resolve_broker`. The tests now simulate a 4-CPU host
and inject the count explicitly, and a guard test pins the injection. `root-composition` was
green on GHA run 49425373032 (job 152136336842).

### E6. Vacuity

No key was vacuous (E4). Skips on the runner, by reason (run 7, read from the JUnit artifacts):

- **stateful, 108 of 19996.** Opt-in proofs that need an explicit variable or a built binary:
  `no built bh (set BH_HOST_LAUNCH_BIN ...)` ×61 and ×4, `BH_STAGED_HQ_SERVICE` ×7, live OTEL
  ×4 and ×1, `loop_probe` ×3. Missing tools: `python3.11 not available` ×7,
  `git-workspace binary unavailable` ×3, `repowise not installed` ×3. Corpora found only through
  `GIT_WORKSPACE` ×6, a systemd user bus ×3, and the `otel` extra or `sigstore` not installed ×4.
  On the factory, `python3.11`, `repowise` and `git-workspace` live in `~/.local/bin`, which the
  fence's tmpfs `$HOME` hides, so those skips most likely happen inside the factory's fence too.
  Their exact local counts were not measured (that would have needed an extra local full lane).
- **packages, 45 of 2353.** `BEADLOG_XTDB_TEST_DSN` unset ×29; the opt-in real-bd scratch-hive
  proofs ×16.
- **root-composition, 9 of 2496**, and **hq-storage, 5 of 273**: opt-in proofs and adapter-shape
  skips.
- **integration** (run 7, both images), 5 of 651: real Herdr ×3, XTDB ×1, observaloop ×1.

`bd` and `dolt` were present and exercised: `require-bd` passed, and the integration lane ran
its Dolt-backed HQ, lease and authority tests (E4).

### E7. Pants: being deprecated, out of scope

Pants is being disabled and deprecated (operator direction, 2026-12-12; phase A is `bh-7a0ig0`),
and the Rust rewrite will not use it. Pants-dependent tests are therefore recorded as
**Pants: being deprecated, out of scope**. They are not a runner capability gap and not a host
coupling to fix, and they are left out of the Verdict and the Recommendation.

- No native key runs a Pants *engine*. None of the 11 `attest-*` recipes or their leaves calls
  `pants` or `_pants`, apart from the `beadhive-pants` package's own tests and the
  `pants_profile` deselection marker (grep of `just --show` for every leaf).
- The Pants-dependent tests seen: `tests/test_beadhive_pants_artifacts.py` imports
  `scripts.pants_launcher` (`:13`) and calls `launcher()` at import (`:16`). Without a launcher
  binary that raises `Pants launcher unavailable`
  (`packages/beadhive-pants/src/beadhive_pants/launcher.py:14`) at collection, in both the
  stateful and the integration lane: one collection error per lane in runs 2-4 (E4). The tests
  that would run Pants are `@pytest.mark.pants_profile` and deselected.
  **Status: Pants: being deprecated, out of scope.**
- *Evidence only, a probe-only workaround:* from run 5 on, `install_toolchain.py` placed the
  pinned `scie-pants` 0.13.2 launcher binary, which was never executed. Run 5's pytest aborted
  for an unrelated reason (`TMPDIR=/var/tmp`, E5e), so runs 6-8 are the ones that show the
  collection errors gone. The workaround becomes moot once Pants is removed, and it is not part
  of the recommended toolchain.

### E8. Setup cost per job (run 7, from the job step timings)

| Step | x86_64 | arm64 |
|---|---|---|
| checkout (full history) | 4 s | 3 s |
| pinned toolchain | 17-19 s | 14 s |
| git 2.55.0 source build | 52-67 s | 60 s |
| `uv sync` + cache warm-up | 3-4 s | 4 s |
| fence (`apt-get install bubblewrap` + sysctl + probe) | 3-4 s | 8 s |

About 80-95 s of setup per job, before the key. The git build is about two thirds of it.

### E9. Nothing else fired, nothing else moved

- On `spike/gha-probe`, only `gha-probe` ran (`gh run list --branch spike/gha-probe`: 8 runs,
  all `gha-probe`). The other workflows cannot fire on this branch:
  - `release.yml` runs on `v*` tags, `release-rehearsal/**` branches and dispatch;
  - `shim-fidelity.yml` runs on pull requests and on pushes to `main`;
  - `promote-stable.yml` runs on dispatch only.
- Each push went through the repo's `pre-push` hook (`bh-fence`, `main-gate`), which passed;
  `--no-verify` was never used. Every push was a fast-forward of `spike/gha-probe` alone,
  with an explicit refspec.

### E10. The final artifact layout (run 8)

Run 8 ([49027657912](https://github.com/beadhive/beadhive/actions/runs/49027657912)) ran the
committed artifact (`.py` carriers, `gha-probe.yaml`) over the full matrix. Every key's outcome,
and every failing test, is the same as in run 7. All 6 fence jobs gave the E2 result again, and
every key job reported `FENCE_STATE=fenced` with no unfenced marker.

| Key | Result | Wall s | Tests: pass / fail / skip | Job |
|---|---|---|---|---|
| `docs` | pass | 7 | n/a | 150803913712 |
| `unit` / arm64 | pass / pass | 3 / 9 | n/a | 150803913700 / 150803913818 |
| `stateful` | fail: the same 8 tests as run 7 | 1068 | 19880 / 8 / 108 | 150803913654 |
| `root-composition` | fail: the same 2 CPU-count tests | 102 | 2485 / 2 / 9 | 150803913767 |
| `integration` / arm64 | pass / pass | 1843 / 1491 | 646 / 0 / 5 each | 150803913482 / 150803913613 |
| `architecture-contracts` | fail: the same host-config error | 42 | n/a | 150803913685 |
| `architecture-contracts-residual` | pass | 33 | n/a | 150803913763 |
| `packages` | pass | 33 | 2308 / 0 / 45 | 150803913708 |
| `bd-cli` | pass | 52 | 86 / 0 / 0 | 150803913674 |
| `hq-storage` | pass | 12 | 268 / 0 / 5 | 150803913636 |
| `rust` | pass | 45 | n/a | 150803913706 |
| `demos` | pass | 67 | n/a | 150803913790 |

## Verdict — **GO** (runner capability)

This Verdict is the **runner-capability finding only**. It is **advisory**, and it is **not the
epic's GO/NO-GO**: that call belongs to the DECISION bead `bh-9isos`, which this spike does not
touch.

A free GitHub-hosted runner can run every attest key's own command inside a proven bubblewrap
fence, on x86_64 and arm64, with pinned `bd` and `dolt` and no vacuous key. The enabler is one
`sudo sysctl` (or an AppArmor profile for `bwrap`) plus a sha256-pinned toolchain. Eight of the
11 keys pass with the factory's coverage: `docs`, `unit`, `packages`, `bd-cli`, `hq-storage`,
`rust`, `demos` and `integration`. `integration` passed on arm64 too: the pinned `dolt` 2.7.7
arm64 asset ran the suite, where `docs/DOLT.md:16-20` records no run on arm64 Linux before.

This is not yet a remote gate that can agree with the factory. The other 3 keys fail on **host
couplings in the tree**, not on the runner:

- `architecture-contracts` reads live operator config (E5c);
- 8 stateful and 2 root-composition tests assume the factory's host: tool locations and
  versions, an installed `herdr`, the CPU count and the host's uptime (E5f, E5g).

Each has a named root cause (the table under Recommendation) and a fix in the tree.
Pants-dependent tests are out of scope (E7).

## Recommendation

**The `bd`/`dolt` pin vs a container image.** A **`bd`/`dolt` pin is required** and sufficient
for capability: `bd` 1.3.4 and `dolt` 2.7.7 from their release assets, with the digests
`flake.nix` already records. No HEAD build is needed (E3). **A prebuilt container image is not
required.** The pinned install takes about 15-20 s, and every key ran without one. An image is
still worth having for parity rather than function: it would carry the factory's git 2.55.0
(today a 52-67 s source build, about two thirds of the setup, E8) and its OpenSSH. It could also
carry the binaries some tests look for (`git-workspace`, `herdr`, `jq` outside `/usr/bin`), but
the better fix for those is the test changes in the table below. `bh-dv4eo` should measure the
cached or image variant before the routing ADR assumes either.

**What a production `gh-actions` backend has to do**, all proven here:

1. **Interim:** install `bubblewrap` and lift the AppArmor userns restriction, with `sysctl` or
   the `bwrap` profile in `fence.py`. Without it, every fenced key fails loudly. This is valid
   only until `scripts/hermetic.sh`'s bwrap fence is retired in favour of container isolation
   (operator direction, 2026-12-12). It is not the long-term isolation mechanism, and the
   replacement will need its own runner proof.
2. Install the pinned toolchain into `/usr/local/bin` (outside `$HOME`): `bd`, `dolt`, `uv`,
   `just`, `osv-scanner`, `markdownlint-cli2`, `cargo-deny`, and git at the version the oracle
   corpus was recorded with (2.55.0 today). Rust and Python come from the repo's own pins
   (Method).
3. Run each key with the local key environment: drop `GITHUB_ACTIONS` and `CI`, set
   `NO_COLOR=1` and `OTEL_SDK_DISABLED=true`.
4. Set one `UV_CACHE_DIR` for the job and warm it, including `packages/_template`'s build
   requirement.
5. Put `TMPDIR` on a short path under `/tmp` (disk on a runner, writable inside the fence, and
   short enough for `AF_UNIX` sockets).
6. Size `BH_GRANT_CPUS` to `nproc`. Check out full history with `persist-credentials: false`;
   use `permissions: contents: read` and no secrets.

**Host assumptions, by root cause, for the planner to turn into beads** (this spike files
nothing). Items 2-5 of the list above work around rows 1-5; a fix in the tree makes the
workaround unnecessary.

| # | Host assumption | Seen as (evidence) | Root cause | Status on the runner |
|---|---|---|---|---|
| 1 | `GITHUB_ACTIONS` unset (no colour codes) | ~50 CLI `--help` assertions and `demo-live-ingress` fail in run 2 (E5a) | Typer forces Rich colour when `GITHUB_ACTIONS` / `FORCE_COLOR` / `PY_COLORS` is set (`typer/rich_utils.py:78-84`); the key inherits the host environment, and `scripts/hermetic.sh:47` scrubs only `BH_VALIDATION_FAIL_FAST` | worked around (probe drops it) |
| 2 | a warm uv cache on another device | `uv sync`/`uv build --offline`: `hatchling was not found in the cache` (E5b) | `cache_locality` picks the empty managed cache by device, not warmth (`src/beadhive/cache_locality.py:383`) | worked around (`UV_CACHE_DIR`) |
| 3 | `TMPDIR` outside `$HOME` | `test_internal_default_derives_from_bh_home_not_tilde` fails (E5e) | the test asserts `tmp_path` is not under `Path.home()` (`tests/test_workspace_root.py:97`) | worked around (`TMPDIR=/tmp/...`) |
| 4 | a short `TMPDIR` (unix socket path ≤ 108 bytes) | 93 integration errors, `Git broker failed to start`, socket path 123 bytes (E5e) | the broker socket sits under the pytest tmp tree (`scripts/hermetic.sh:70`; `tests/test_hq_authority_backend.py:137`, `:177-180`) with no length check | worked around (short `TMPDIR`) |
| 5 | the recording host's git version | 2 oracle-corpus tests refuse on git 2.56.1 (E5d) | each case records `git --version` and refuses a difference (`tests/harness/oracle_corpus.py:103`, `:450-456`) | worked around (git 2.55.0 source build) |
| 6 | live operator config and a registered hive | `architecture-contracts` rc 1 (E5c) | `scripts/check_native_impact_map.py:136-137` reads `config.load()` and the hive registry; `scripts/check_attest_catalog.py:102-111` fails closed on an empty live catalog | **open** at this record. *2026-12-14:* **already fixed** by bh-dyl0ba (committed snapshot: `26a49ca94`) and bh-phbv8n (`41a7c4ff7`, `fada74567`); evidence in bh-whwszb (E5c) |
| 7 | ≥ 12-16 CPUs | 2 root-composition tests get budget 4.0 (E5g) | `resolve_broker` caps at `os.cpu_count` (`src/beadhive/validation_broker_engine.py:108`, `:146-150`); the tests' injected `cpu_count` does not reach it (`:341`) | **open** at this record. *2026-12-15:* **fixed** by bh-8sohkz (`4305a611a`, landed `890cb48d7`); masked in the tests since `ddd1c7801` (bh-zrvral) |
| 8 | jq not in `/usr/bin` | stateful 1-2 (E5f) | the test hides jq with `PATH=<stub>:/usr/bin:/bin` (`tests/test_osv_license_gate.py:214-226`); the image's jq is `/usr/bin/jq` | **open** at this record. *2026-12-15:* **already fixed** by `ddd1c7801` (bh-zrvral); evidence in bh-x37bgk |
| 9 | an OpenSSH without DSA | stateful 3 (E5f) | the test requires `ssh -Q key` ⊆ `_KEY_TYPES` (`tests/unit/modules/config/test_document_validation.py:408-414`); `src/beadhive/signer_policy.py:32-43` has no DSA | **open** at this record. *2026-12-15:* **already fixed** by `7a98360c2` (bh-sesnwe), signer policy unchanged; evidence in bh-x37bgk |
| 10 | every always-required dep installed (doctor) | stateful 4-5 (E5f) | the tests hide only `bd` (`tests/test_doctor.py:2762`, `:2783`); doctor checks every always-required dep (`src/beadhive/doctor.py:3428`), including `git-workspace` (`src/beadhive/deps.py:303-308`) | **open** at this record. *2026-12-15:* **already fixed** by `ddd1c7801` (bh-zrvral); evidence in bh-x37bgk |
| 11 | a `herdr` binary on `PATH` | stateful 6-7 (E5f) | `spawn` / `ps` / `watch` gate on `shutil.which("herdr")` (`src/beadhive/integrations/herdr/application_services.py:918-923`, `:2955`, `:3821`, `:4535`); the two tests do not stub it. Read from the code, not reproduced | **open** at this record. *2026-12-15:* **already fixed** by `bd4f69e74` (bh-rbvkgv); evidence in bh-x37bgk |
| 12 | host uptime over ~985 s | stateful 8, `HqDeadline` (E5f) | the test freezes the adapter's clock at 1000.0 but not `hq_control_plane`'s, whose deadline is real `time.monotonic()` + 15 s (`src/beadhive/hq_control_plane.py:3862`, `:3563`; `tests/test_hq_api_e2e.py:68`, `:210-211`). Read from the code, not reproduced; no-timing-dependent-tests rule (bh-91j1j) | **open** at this record. *2026-12-15:* **already fixed** by `bd4f69e74` (bh-rbvkgv); evidence in bh-5claop |
| — | Pants launcher binary present | collection error, `tests/test_beadhive_pants_artifacts.py:16` (E7) | collection-time `launcher()` call | **Pants: being deprecated, out of scope** |

*Note, 2026-12-15 (bh-vkfjje, epic bh-kc14z0).* Rows 6-12 are closed in the tree; the cells
above keep the status at this record and add the fix. Every fixing commit landed after this
record (2026-12-12 21:16Z). Run
[49425373032](https://github.com/beadhive/beadhive/actions/runs/49425373032) (2026-12-15) tested
`9c284db2b`, the merge of container tip `4a2c6d978` with `main` at `1d0fda527`, and every job
was green: `architecture-contracts-1-of-1` (job 152136336796; row 6), `root-composition-1-of-1`
(job 152136336842; row 7) and `stateful-1-of-4` to `-4-of-4` (jobs 152136336805, 152136336937,
152136336855, 152136336875; collect 152140914583; rows 8-12). The trust ADR's Amendment C12
(`docs/design/remote-verdict-trust-adr.md`, proposed 2026-12-15) cites this. It also records a
caveat on `root-composition` that is not one of these rows: the validator fence's closed network
(bh-rlgnua) stops its release-smoke step from reaching PyPI, which bh-l3b2y8 addresses.

Two more observations do not need a bead from this spike: `/var/tmp` is read-only inside the
fence (E5e, a probe choice), and
`test_work.py::test_leaf_landed_on_main_proof_refuses_broken_provenance[nonancestor]` was
intermittent on the runner with no captured cause (E5f).

**For `bh-dv4eo`**:

- The walls in E4 and E10 are cold runs, and the CPU model changes per job (stateful 676-1068 s
  across six runs, E1), so it needs several samples per key.
- At 4 workers, integration is the long pole (31-38 min on x86_64, 25-28 min on arm64) and
  stateful is next (11-18 min). Both are the sharding candidates.
- Setup costs about 80-95 s per job, two thirds of it the git build.
- The workflow, scripts and run URLs here are the starting point. Its own files belong under
  `docs/spikes/artifacts/bh-dv4eo/`.
