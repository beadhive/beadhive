# Spike `bh-tc117` — does bd 1.3.4 qualify on Dolt 2.3.x, and should the pin move?

**Bead:** `bh-tc117` · **Seat:** `dev/bdlatest` · **Type:** research-only (no product code)
**Feeds decision on:** the bd pin in `flake.nix`, `bh-4vcb2` (Gas City sessions), `bh-7xae3`
(bd 1.4.x and its Dolt)

Run on 2026-11-27 on the x86_64 Linux factory, branch based on main `0b25ff6c`.

## Question

Do the floor, bd 1.3.0, and the latest stable 1.3.x, both on Dolt 2.3.x, pass the same
qualification checks, and is it safe to move the pin? Operator scope (bead comment): no bd 1.4
candidate and no Dolt 2.4 or later. Neither was downloaded or run. This spike changes no pin,
canary range or host install.

## Method

### Versions

- Latest stable bd: **v1.3.4** (2026-11-04), tag commit
  `7ef2fd05eb0cd3bdbde051f93cfc14ccf270cdde`. Only 1.4.0 release candidates were newer.
- Newest Dolt 2.3.x: **2.3.5**, the version already pinned. The repository has no later 2.3 tag.
- Floor: bd 1.3.0 (`f45b249ce`), the nix-provided host binary.

### Download and verification

`beads_1.3.4_linux_amd64.tar.gz` and `checksums.txt` went into a new empty folder,
`~/scratch/gc-sandbox/tools/bd-1.3.4-download/`, and were extracted into another,
`tools/bd-1.3.4/`. Checked before anything ran:

| Item | Value |
|---|---|
| Archive SHA-256 | `175c26904bde3ff9168d2282ff6b56f17b17f60c22fa5acb3dacc9fb3465303a` |
| Match | `checksums.txt` line (`sha256sum -c`: OK) and the GitHub asset digest |
| `checksums.txt` SHA-256 | `802939da873bde8c975f8fa3c5f60bdc4e330e76f1d04f8137247a1f2a6c1f28` |
| `gh attestation verify` | passed: `release.yml@refs/tags/v1.3.4`, source `7ef2fd05…` |
| `bd` 1.3.4 binary SHA-256 | `9185e9798ba044b288e781f7d57f28a48f558654e94572473e49991826e69930` |
| `bd` 1.3.0 binary SHA-256 | `fb387d28410390eb9f0ef81f242a0c789c632f0024f58fe6a8b02d3f06ea20ef` |

### The fence, and how each run proved which `bd` executed

A `PATH` override can fail to reach a test, so none selected the binary. Apart from Gas City,
which has its own `bwrap` sandbox, each lane ran as: scrubbed environment (`env -i`, no
credentials), then `scripts/hermetic.sh` (private network with loopback only, read-only host,
empty `HOME`), then a nested mount namespace that places the chosen binary over the host bd's
own `/nix/store` path, then the `just` recipe (unedited) or the test command. Every way of
resolving `bd` on `PATH` or by that store path therefore gets the chosen binary. The checkout's
`.beads` pointer was also covered by a tmpfs. The core of the wrapper, which must only run
inside the fence (the `.gitignore` bind was added late; see the gate-lock test in section 2):

```sh
HOSTBD="$(readlink -f "$HOME/.local/bin/bd")"
exec bwrap --dev-bind / / --tmpfs "$PWD/.beads" \
  --ro-bind "$PWD/.beads/.gitignore" "$PWD/.beads/.gitignore" \
  --ro-bind "$CHOSEN_BD" "$HOSTBD" --die-with-parent -- "$@"
```

Three kinds of proof:

1. **Shell preflight** (every fenced lane): prints the resolved path, its SHA-256, `bd version`,
   Dolt version and network interfaces, and exits non-zero unless hash and version match.
2. **pytest plugin** (every pytest lane): each pytest process logs `which`, real path, SHA-256
   and version, and an audit hook hashes every `bd` the test process spawns itself. Every record
   carried the expected hash. Counts below include one version probe per pytest process (3 at
   `-n 2`). Grandchildren, such as a `bh` subprocess calling `bd`, are not counted; the mount
   covers them.
3. **Gas City:** the sandbox launcher prints the binary, a sampler hashes `/proc/<pid>/exe` of
   live `bd` processes, and the store records `bd_version`.

xdist was capped at 2, and every pytest lane ran under the shared validation lock.

One slip: before the `.beads` cover existed, a smoke test ran `bd version` (1.3.4) once with
the worktree as its directory, and bd noticed the live pointer (a permissions warning). That
run had no route to the shared server (private network, no Dolt unix socket) and a read-only
`.beads`. The live `.local_version` files still read `1.3.0`.

## Evidence

### 1. Required lanes

| Check | bd 1.3.0 | bd 1.3.4 | `bd` spawns seen (1.3.0 / 1.3.4) |
|---|---|---|---|
| `just fence-canary` | PASS, 24 passed | PASS, 24 passed | 116 / 116 |
| `just attest-bd-cli` | PASS, 82 passed | PASS, 82 passed | 191 / 191 |
| `just attest-hq-storage` | PASS, 268 passed, 5 skipped | PASS, same | 3 / 3 (probes only) |
| Conformance kit, static | PASS, GO 6/6 | PASS, GO 6/6 | shell preflight |
| Conformance kit, `--loop` | PASS, GO 7/7 | PASS, GO 7/7 | shell preflight |
| Gas City 1.5.1 split storage | PASS | PASS | sampler, see 4 |

- **`hq-storage` says nothing about bd.** Its only `bd` spawns were the plugin's own probes.
- The canary's proof line does not appear in `just fence-canary` output under xdist
  (`bh-ilc4v`). The same version test with `-n 0` printed `bd 1.3.0` and `bd 1.3.4`, each with
  `dolt 2.3.5`.
- The conformance runs drove the shipped `LocalRuntime` through a small factory. Both
  versions used a real `BdHive` store (the factory printed the hive class), and the verdict was
  a plain `GO`, not the labelled `FileHive` fallback.

### 2. Wider real-`bd` coverage

The listed recipes exercise little of the `bd` behaviour `bh` relies on, so the
integration-marked tests of 56 of the 64 files that a text search found using real `bd` also
ran on 1.3.4, with no skips reported. Only failures were re-run on 1.3.0.

| Batch | Files | bd 1.3.4 | `bd` spawns seen |
|---|---|---|---|
| 5 | 33 | 151 passed, 1 failed | 3665 |
| 6 | 12 | 42 passed | 1549 |
| 7 | 11 | 16 passed, 1 failed | 313 |

| Failure | 1.3.0 | Cause |
|---|---|---|
| `test_two_store_e2e_int.py::test_bootstrap_order_…` | passes | test assumption, below |
| `test_gate_lock_gitignore_int.py::test_bd_read_…` | passes | this spike's harness, below |

- **Two-store test (`bh-sin6a`).** bd 1.3.3 added a best-effort `GET /repos/{owner}/{repo}`
  before the GitHub issue list. The stub fails whichever request arrives first, so the lookup
  absorbs the injected failure. The stub's request log confirmed the order. With the failure
  applied only to the issue request (a plugin outside the repo), the test passed on both
  versions. This is deterministic and would turn the integration lane red after a pin move.
- **Gate-lock test.** The first harness covered all of `.beads`, hiding the tracked
  `.gitignore` the test copies (`FileNotFoundError`). Every earlier lane ran with that cover.
  With that one file exposed, the test passed on both 1.3.4 and 1.3.0.
- **`bd serve` HTTP contract (opt-in `real_service` tests).** 1.3.0: 22 passed, 1 skipped.
  1.3.4: 21 passed, 1 failed, 1 skipped. The failure is a hard-coded
  `bd_version == "1.3.0"` assertion (`bh-r86oa`); the client itself accepts `>=1.3.0,<2`. With
  only that line relaxed in a copy outside the repo, that file passed 3/3 on both. The skip on
  both is the review test, which needs a `bh host beads start` directory.

**Not run:** `test_cluster_rewind_int`, `test_epoch_fencing_int`, `test_fence_composed_int`,
`test_fence_orphan_int`, `test_writer_fencing_fixture_int` and
`spikes/test_bh_32379_cutover_int`, left out to stop holding the shared validation lock. The
other two of the 64 ran as part of the fence canary. The full integration lane was not run.

### 3. Schema and mixed-version compatibility

A disposable external `dolt sql-server` (2.3.5) inside the same outer fence, with both
binaries called by absolute path and their hashes logged. All 162 logged `bd` operations in the
probe succeeded.

- **No schema change.** Tables, columns, views, triggers and migration rows (schema v66, 26
  ignored migrations) were identical: as created by 1.3.0, after 1.3.4 reads, after 1.3.4
  writes, and after 1.3.0 used it again. A fresh 1.3.4 store matched a fresh 1.3.0 store, apart
  from the database name. `bd migrate schema` on 1.3.4 answered `Schema already at v66`.
  The changelog also says 1.3.1 through 1.3.4 add no migration.
- **1.3.0 still works on a store 1.3.4 touched or created.** Reads and writes succeeded,
  including create, claim, labels, metadata, comments, dependencies, gates, close and reopen.
  It saw the 1.3.4 comment, and `bd history` output was identical from both.
- **What 1.3.4 does leave behind:** in the Dolt-ignored `local_metadata` table, `bd_version`
  becomes `1.3.4` and a new `bd_version_max` row appears, even after reads only. Dolt HEAD is
  unchanged but `dolt_hashof_db()` changes; 1.3.0 reads alone left it unchanged. Each CLI
  rewrites `.beads/.local_version` with its own version. 1.3.0 reported no error about these.
- **Mixed `bd serve` and CLI:** a 1.3.0 server returned a bead written by the 1.3.4 CLI, and the
  reverse (HTTP 200). Both advertise the same 40 capabilities. The upstream `openapi.v0.yaml` at
  the two release commits is byte-identical.
- Not probed: embedded-mode schema, migrating an older store with 1.3.4, and `bd dolt
  push`/`pull` between clones on different versions.

### 4. Gas City 1.5.1 split storage

`work/init.sh` then `work/split-setup.sh`, rebuilt from empty for each version, then a store
report (create, list, ready, SQL markers, `recompute-blocked`, storage status).

| | bd 1.3.0 | bd 1.3.4 |
|---|---|---|
| Steps with non-zero rc | 0 | 0 |
| Migration | 11 beads copied, converged, 0 stranded | same |
| Sampled `bd` processes (fresh build, 3 logs) | 223, 462, 123, all `fb387d28…` | 223, 460, 123, all `9185e979…` |

The logs differ only in PIDs, ids and timing, the version markers and a 0.1 MB store size. Both show
the same `gc status` `partial status` lines. No agent ran in the sandbox. The 1.3.0-built city
was then switched in place to 1.3.4 and back: every step returned 0 and 0 beads were stranded.
In the 1.3.4 switch, one sampled process exited before it could be hashed; the other 144 matched.

**Picking a version in the reusable sandbox** (`~/scratch/gc-sandbox`, left with a clean
1.3.0-built split city, stopped):

```sh
./run-sandbox.sh <cmd>                      # host bd 1.3.0, the default
GC_SANDBOX_BD=1.3.4 ./run-sandbox.sh <cmd>  # checked against tools/bd-1.3.4.sha256
```

The launcher prints the binary on stderr and mounts a non-default one only inside the sandbox.
`tools/` is now read-only in there. `work/bdwatch.sh` and `work/store-report.sh` are new, and
the run logs are in `logs/`.

### 5. Upgrade notes and known issues (1.3.1 to 1.3.4) as they touch `bh`

| Upstream item | Relevance found |
|---|---|
| `.beads/.env` key allowlist (1.3.3; 1.3.4 restores `GT_ROOT`) | `bh` sets `BEADS_DOLT_SERVER_HOST` in the process environment (`hive_forward.bd_env`); no code found that writes `.beads/.env`. Hand-edited files on hosts were not inspected |
| `bd delete` needs full ids | the two calls found pass ids taken from bd |
| `bd dolt status --json` shape (1.3.1) | proxied workspaces only |
| `bd sql` multi-statement output (1.3.1) | no parser of `rows_affected` found |
| Strict `BEADS_DIR` (1.3.1) | two-store tests passed apart from the stub test |
| Extra `bd github` request (1.3.3) | `bh-sin6a`. Upstream also warns that if the lookup fails for a renamed repo, a pull can import linked issues again |
| `bd recompute-blocked` once (1.3.2) | `bh-8t4u9`, below |

**Fixes that argue for moving.** The changelog lists these as fixed after 1.3.0 and included
in 1.3.4: a committed `.beads/.env` or an option-shaped remote URL could run a command
(security); `bd delete` could delete a different issue whose id starts with a missing one;
`bd doctor --fix` could import a tracked `issues.jsonl` over a server database (`bh` itself
only calls `bd doctor --json`); a least-privilege Dolt user could not run some writes. 1.3.2
also fixes a lost-write bug the changelog attributes to the 1.3.1 line, so do not stop at
1.3.1. None of these was reproduced here, including whether each is present in 1.3.0.

**Not fixed in 1.3.4** (not exercised): bd can send credentials to endpoints named in shared
configuration (upstream #7886); a server-mode workspace with a stale `.beads/dolt/<database>`
copy can push, pull or reset from it; `reset-data` through a running server can empty a remote;
and a clone that adopted migration 0062 by pull or bootstrap has an empty `events` table
(#7039), where `bd compact` or `bd flatten`, already forbidden here, would destroy the history
needed to restore it.

**`recompute-blocked` (#7037).** Upstream says stores that crossed migration 0059 under bd
1.3.0 or later on Dolt older than 2.4.0 can have wrong stored `is_blocked` flags, hiding beads
from `bd ready`. Both qualified versions run on such a Dolt, and upgrading does not repair it.
On disposable stores both versions set the flags correctly through ordinary writes, and
`recompute-blocked` corrected 0 rows. Both refused to run it right after `bd dep add` left
`issues` uncommitted, until `bd dolt commit`. The migration-time damage was **not** reproduced.
Whether any real hive is affected was not checked.

## Verdict — **GO**

bd 1.3.4 with Dolt 2.3.5 qualifies, and the 1.3.0 floor passes the same required checks. The
schema is unchanged and the tested mixed use works in both directions. The failures traced to a
`bd` behaviour change or version literal are in tests, not in `bh` product code. This does not
cover the files and paths listed as not run or not probed.

## Recommendation

**Move the pin from 1.3.0 to 1.3.4, in its own bead, after `bh-sin6a`.** Keep the floor at
1.3.0 (`MIN_ATOMIC_CLAIM_BD`) and keep both canary ranges: `>=1.3.0,<1.4` already admits
1.3.4, and Dolt stays at 2.3.5. The move would touch:

- `flake.nix`: version, release URL, release commit `7ef2fd05…`, the three asset names and
  hashes, and the comments that name 1.3.0. SRI hashes, the last two derived from
  `checksums.txt` only (those archives were not downloaded):
  - `x86_64-linux`: `sha256-F1wmkEveP/kWjSKC/2tW8XsX9gwi+lrLPazJ+zRlMDo=`
  - `aarch64-linux`: `sha256-9O5us+x5uy1+udcXxz77y2+nY8xw9ya00FW3Kv3WitU=`
  - `aarch64-darwin`: `sha256-sIqcFb/4DEIjXzKUb5SmVmp9kJRP6K/kXz/S81BZbNs=`
- `docker/toolchain-metadata.json`, regenerated with `just toolchain-metadata`; then the image.
- `tests/test_flake_toolchain.py` (version, commit and hash literals) and
  `tests/test_channel_toolchain_policy.py` (it expects `1.3.0` from the real tree). The minimum
  in `scripts/check-channel-toolchain.py` stays.
- `bh-sin6a` (needed for a green gate) and `bh-r86oa` (opt-in tests).
- No `beadhive-beads-client` regeneration; its README commit reference is optional to update.
- After installing: `just fence-canary`, the full land gate including the files not run here,
  then each host's profile and a restart of its `bd serve` processes (operator steps).

Not verified: building the 1.3.4 flake package (the upstream binary ran unpatched) or the
image, and any non-x86_64 platform.

Separately, and not waiting for the pin, the operator should decide on `bh-8t4u9` (check the
fleet for #7037). Related: `bh-ilc4v` (canary proof line). `bh-7xae3` can start from this
1.3.x baseline.
