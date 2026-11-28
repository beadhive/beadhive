# Spike `bh-1s45i` — does the full integration lane pass on bd 1.3.4 and the 1.3.0 floor?

**Bead:** `bh-1s45i` · **Seat:** `dev/intlane` · **Type:** test run (no product code)
**Feeds decision on:** `bh-6ypq2` (the first release with the Gas City runtime)

Run on 2026-11-28 on the x86_64 Linux factory. **Commit tested: `e5bb47bb`** (local main,
which carries the bd 1.3.4 pin from `bh-8vbci` and the Dolt 2.3.5 changes from `bh-ya8hk`).
This branch adds only this report, so the code under test is unchanged.

**A rerun on the final release commit is still required.** It belongs to `bh-6ypq2`; this
result covers `e5bb47bb` only.

## Question

Does the complete land-gate integration lane (`just test-integration-land`: root `tests`,
`-m integration`) pass on bd 1.3.4 and on the bd 1.3.0 floor, with proof of which `bd`
binary ran? And can the never-built pieces be built here: the aarch64-linux and
aarch64-darwin packages and the container image?

Not asked: anything about bd 1.4 or Dolt 2.4, and no change to the host bd, Dolt or Nix
profile. The host bd is 1.3.0 and stayed 1.3.0.

## Method

### Binaries

| Version | Binary (inside the fence) | SHA-256 |
|---|---|---|
| 1.3.4 | `/nix/store/ks17wgh7…-beads-1.3.4/bin/bd`, the flake package of this commit | `23ffd26ec89991408337e15501073a525778412fd39b0a8f27904309d9a65c75` |
| 1.3.0 | `/nix/store/b7lc4xl3…-beads-1.3.0/bin/bd`, the host's own bd | `fb387d28410390eb9f0ef81f242a0c789c632f0024f58fe6a8b02d3f06ea20ef` |

The 1.3.4 package is the one the pin installs: `nix eval .#packages.x86_64-linux.beads`
on this commit gives that derivation (`fs1agz44…-beads-1.3.4.drv`) and output path. Its
source is the fixed-output archive `beads_1.3.4_linux_amd64.tar.gz`, SHA-256
`175c2690…5303a`. That value matches the line in the release's `checksums.txt` (fetched
again for this run; file SHA-256 `802939da…c1f28`, the same file `bh-tc117` verified with
`gh attestation verify`) and the SRI hash in `flake.nix`. The package binary differs from the
upstream archive's (`9185e979…`) only because `autoPatchelfHook` rewrites the ELF
interpreter.

### The fence

Every test process ran through this chain. The steps inside `scripts/hermetic.sh` (bwrap)
only run when `BH_HERMETIC_FENCE=1`; `BH_HERMETIC=0` was never set.

1. `env -i` with a fixed `PATH`, `HOME`, `LANG` and the run variables only. That removes
   every credential and token in the caller's environment.
2. `scripts/hermetic.sh` (unedited): read-only host, private network with loopback only,
   own PID namespace, `HOME` on an empty tmpfs.
3. A nested bwrap mount namespace (the run harness) that hides more of the host than the
   stock fence does:
   - empty tmpfs over `/data`, `/run`, `/etc/beadhive`, `/var/tmp` and the Nix daemon and
     GC socket directories;
   - rebinds only the checkout (read-write, with `.git` and `.beads` read-only again), the git
     common dir (read-only), the scratch dir and the report dir;
   - mounts the chosen `bd` over **every** regular `*/bin/bd` file in `/nix/store`: 1.3.0,
     1.3.0-rc.1, HEAD-50763fc and 1.3.4. Every profile and toolchain symlink resolves to one
     of those four, so a `PATH` lookup, the `~/.local/bin` and `~/.nix-profile` links and any
     absolute store path all reach the chosen binary.
4. A shell preflight that exits non-zero unless every `bd` on `PATH` and every
   `/nix/store/*/bin/bd` hashes to the expected value and `bd version` matches.

The hermetic scratch is on `/data`, not RAM, but it is mounted inside at the usual
`/tmp/bh-hermetic-XXXXXX` path. Unix-socket paths are therefore the same length as in an
ordinary gate. A first attempt used the long `/data` path directly; there,
`test_hq_authority_backend` failed in setup with "Git broker failed to start" because the
socket path was over the 108-byte limit. That was the harness's fault. With the short path
the same test passed, and so did the whole file. The aborted run is not counted below.

**What the fence was shown to hide, checked from inside before the first run** (each lane's
`prove.log` repeats this):

- `HOME` holds only `.cache`, `.local` and `.nix-profile`. There is no `~/.beadhive`,
  `~/.beads`, `~/.config`, `~/.ssh`, `~/.gitconfig` or `~/.claude`, and
  `git config --global` finds no file.
- `/data` shows only the bound paths: no shared Dolt data dir, no hive root or credentials, no
  agent state. `/etc/beadhive` (Dolt TLS and daemon config) is empty.
- There are 0 Unix sockets outside `/proc`, `/sys`, `/dev` and `/nix/store`. The stock fence
  alone still shows `/run`, which holds the Docker, containerd and frame-bridge sockets.
- TCP to 127.0.0.1 is closed on 3308 (the shared Dolt server), 8420 (host daemon) and the
  other live Dolt ports. The only network interface is `lo`.
- The git common dir and `.beads` are read-only: `git config --local` fails with
  "Read-only file system".

### Proof of the binary that ran

- **Shell preflight**, as above, in every run.
- **pytest plugin** (`-p bd_proof`). Each pytest process (controller plus 2 workers) records
  `which bd`, its real path, SHA-256 and `bd version`. An audit hook hashes every `bd` that
  the test process spawns itself.
- **`/proc` sampler.** A process inside the fence's PID namespace scans `/proc` every 0.2 s
  and hashes the executable of every live process whose image is named `bd`. That covers
  grandchildren too, such as `bh` subprocesses, `bd serve` and `db-proxy-child`.

### Load and coverage

- `-n 2` with `--dist worksteal`, `BH_DOLT_SLOTS=12`, and a 2400 s watchdog for each chunk
  (`BH_TEST_TIMEOUT_SECONDS`).
- Collection (`--collect-only -m integration tests`) found **545 tests in 109 files**, the
  same 545 ids on both versions (18,004 others deselected). The last land-gate report on this
  host (2026-11-26, host bd 1.3.0) also had 545 tests.
- The lane ran in **8 chunks by file**, packed by the per-file times of that gate report. Each
  chunk took the shared validation lock on its own and released it after. The chunks
  partition the 109 files with no file repeated. The executed JUnit ids equal the collected
  ids, with 0 missing and 0 extra, on each version.

## Evidence

### 1. Full integration lane

| Chunk | Files | bd 1.3.4 | bd 1.3.0 |
|---|---|---|---|
| 1 | 1 | 71 passed (647 s) | 71 passed (644 s) |
| 2 | 10 | 67 passed, 1 skipped (556 s) | 67 passed, 1 skipped (549 s) |
| 3 | 15 | 55 passed (654 s) | 55 passed (649 s) |
| 4 | 16 | 58 passed (642 s) | 58 passed (637 s) |
| 5 | 16 | 45 passed (736 s) | 45 passed (726 s) |
| 6 | 16 | 59 passed (729 s) | 59 passed (719 s) |
| 7 | 16 | 137 passed (631 s) | 137 passed (640 s) |
| 8 | 19 | 48 passed, 4 skipped (690 s) | 48 passed, 4 skipped (682 s) |
| **Total** | **109** | **540 passed, 5 skipped, 0 failed = 545** | **540 passed, 5 skipped, 0 failed = 545** |

**No failures and no errors on either version**, so nothing needed a fix or a failure bead.
`bh-sin6a` and `bh-r86oa`, the two failures `bh-tc117` traced to 1.3.4, did not recur: the
first is closed as fixed, and the second (also closed) lives in the opt-in `real_service`
tests, which are not in this lane.

### 2. Skips (identical on both versions and identical to the 2026-11-26 gate)

| Test | Reason |
|---|---|
| `tests/test_observaloop.py::test_live_profile_roundtrip` | `observaloop-mcp` not resolvable or reachable |
| `tests/test_herdr_workspace_binding_real.py::test_real_herdr_binds_after_create_and_attach_then_releases_before_remove` | opt-in: `BH_TEST_HERDR_REAL_BINDING=1` |
| `tests/test_herdr_workspace_binding_real.py::test_real_herdr_unavailable_at_bind_keeps_the_native_worktree` | opt-in: `BH_TEST_HERDR_REAL_BINDING=1` |
| `tests/unit/integrations/test_herdr_independence.py::test_real_herdr_protocol_smoke_is_explicitly_opt_in` | opt-in: `BH_TEST_HERDR_SESSION` |
| `tests/test_backfill_store_xtdb_int.py::test_apply_store_xtdb_loads_a_fixture_plan_into_a_real_node` | no `BEADLOG_XTDB_TEST_DSN` (no XTDB node) |

None of the five exercises `bd`. They are not passes.

### 3. Which `bd` ran

| | bd 1.3.4 lane | bd 1.3.0 lane |
|---|---|---|
| pytest processes reporting (8 chunks × 3, plus 1 nested pytest) | 25, all `23ffd26e…`, `bd version 1.3.4 (7ef2fd05e)` | 25, all `fb387d28…`, `bd version 1.3.0 (f45b249ce)` |
| `bd` spawns by pytest processes, hashed | 6,827, all `23ffd26e…` | 6,824, all `fb387d28…` |
| Live `bd` processes sampled from `/proc` (distinct PIDs) | 8,408, all `23ffd26e…` | 8,409 `fb387d28…`, plus 2 that hashed as `/bin/sh` |
| Other `bd` hash seen | none | none |

The 2 `/bin/sh` samples are `a6f559e0…`, which is `/bin/sh` (dash), not a bd build. The
sampler reads the process's link name and then hashes the image in two steps. A process that
replaced its image with `sh` between those steps would give exactly this result.

### 4. Integration tests outside the lane, in `packages/`

**Yes, `packages/` holds integration-marked tests that `test-integration-land` omits.** The
lane collects root `tests` only:

- `packages/beadhive-bd-cli/tests/test_ports_real_bd.py` and `test_coordination_int.py`:
  real `bd`. They run in `just bd-cli-check` (the `bd-cli` attest key), which has no `-m`
  filter.
- `packages/beadhive-hq-storage-dolt/tests/test_dolt_semantics_int.py`,
  `test_hq_storage_dolt_contract.py` and `test_hq_storage_dolt_adapter.py`: real Dolt, no
  `bd`. They run in `just hq-storage-check`.
- `packages/beadlog-xtdb/tests/test_beadlog_xtdb_int.py`, `…_loader_int.py` and
  `…_reader_int.py`: opt-in. They need an XTDB node and skip without one.

They were run in the same fence, `-m integration`, on both versions:

| | bd 1.3.4 | bd 1.3.0 |
|---|---|---|
| Result | 138 passed, 34 skipped, 0 failed | 138 passed, 34 skipped, 0 failed |
| `bd` spawns / sampled processes | 191 / 190, all `23ffd26e…` | 191 / 190, all `fb387d28…` |

The 34 skips are the same on both versions: 29 in `beadlog-xtdb` (no `BEADLOG_XTDB_TEST_DSN`),
and 5 contract cases in `beadhive-hq-storage` that this adapter does not support (2 need a
controllable store clock, 3 because its records are not `AtomicRecord`s).

### 5. Platforms and the container image

| Artifact | Result | Why |
|---|---|---|
| `packages.x86_64-linux.beads` (1.3.4) | **built** | Already in the store from the pin move. The image build below rebuilt the same derivation from scratch inside a container, and the result has the same binary hash |
| `packages.aarch64-linux.*` (`beads`, `bh`, `image`, `metadata`) | **not built** | The derivations are `system = aarch64-linux`. This x86_64 host has no aarch64 emulation (binfmt) and no remote builder (`builders` is empty, and `/etc/nix/machines` does not exist). Adding either was out of scope |
| `packages.aarch64-darwin.*` | **not built** | `system = aarch64-darwin` needs a macOS builder, and there is none here |
| Container image, `core` and `agent`, linux/amd64 | **built** | Details below |
| Container image, linux/arm64 | **not built** | `just image-cross` needs QEMU binfmt registered with `--privileged` (`just image-qemu`), which is a host configuration change |

What was checked for aarch64 without building it:

- All four aarch64 derivations evaluate on this commit.
- The two release archives were downloaded again. Their SHA-256 values match `checksums.txt`
  and the SRI hashes in `flake.nix`: `linux_arm64` `f4ee6eb3…68ad5` and `darwin_arm64`
  `b08a9c15…96cdb`.
- Each archive has the layout the `installPhase` expects (`bd`, `LICENSE`, `README.md`,
  `CHANGELOG.md`). The binaries are an aarch64 ELF and an arm64 Mach-O. Neither was run.

**The image** was built with `docker buildx bake default` (the `just image` bake, with these
differences):

- the native platform only;
- output to OCI tarballs on `/data` instead of `--load`, so that nothing is added to the
  host's image store;
- `REGISTRY` and `TAG` set to non-default values, so that no existing tag is overwritten.

It finished in about 3 minutes with rc 0. Inside the build:

- `nix build path:/src#image` built `beads-1.3.4` from the same derivation
  (`fs1agz44…`) and Dolt 2.3.5.
- The `toolchain-metadata.json` drift check passed.
- The image's `opt/toolchain/bin/bd` resolves to `beads-1.3.4`, with SHA-256 `23ffd26e…`.
  That is the same binary as the 1.3.4 lane above, in both `core` and `agent`.
- `/etc/beadhive/image-manifest.json` records `bd 1.3.4 (nix:beads)` and `dolt 2.3.5`.

Manifest digests: `core` `sha256:e239bf95…f3586` and `agent` `sha256:d6d0ff93…a005bc`. No
container was run, and nothing was pushed or published.

**Finding, filed as `bh-n02tb`:** the same image ships **bh 0.7.1 from PyPI**, because
`docker-bake.hcl` still defaults `BEADHIVE_VERSION` to `0.7.1` while the checkout is 0.41.0.
The pairing of bd 1.3.4 with bh 0.7.1 is not tested anywhere. This is not a build failure,
and the bd half of the image is as pinned.

## Verdict — **GO**

The complete integration lane passes on bd 1.3.4 and on the 1.3.0 floor at `e5bb47bb`: 545
of 545 collected tests ran on each version, with 540 passed, 5 skipped (same skips, all
unrelated to `bd`) and 0 failed. Every hashed `bd` process was the intended binary.

The image builds with the 1.3.4 pin. The aarch64 packages and the arm64 image are not built,
for the reasons given above.

## Recommendation

- `bh-6ypq2` must rerun the lane on the final release commit. This result does not carry over
  to a later tree.
- Build the aarch64-linux and aarch64-darwin packages, and the arm64 image, on a native
  runner or a Mac before claiming those platforms for the release. Only the archive hashes and
  binary formats are verified here.
- Decide `bh-n02tb` (the bh 0.7.1 default in the image) before an image is published.
- Not verified here:
  - the opt-in `real_service` `bd serve` contract tests (their 1.3.0 version literal was
    fixed in `bh-r86oa`, but they were not rerun here);
  - the Herdr, Observaloop and XTDB opt-in tests;
  - running the built image;
  - any host other than this one.
