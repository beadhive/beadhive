# Choosing the version with `just bump`

`just bump` is the local, reversible half of a release (signed release commit, changelog, tag).
It first runs the oracle drift gate (`just check-oracle-drift`): a native-owned operation whose
Python no longer matches its recorded corpus refuses the bump and names the operation (ADR
Decision 9 rule 6). The same recipe then runs the oracle anti-cheat gate
(`tests/harness/oracle_anticheat.py check`, bh-3gbjky), so a tree whose anti-cheat check fails (a
dropped baseline case, an unpinned spawn, an unscanned source) also refuses the bump, naming the
failure, before the release transaction runs.
`just release` stays the one-way step. The version is chosen one of three mutually exclusive ways:

| Form | Meaning |
|---|---|
| `just bump` | Commitizen computes the version from the commits. |
| `just bump --increment PATCH` | Commitizen computes it under your `cz bump` flags. The same flags go to the prediction (`scripts/next-version.sh --get-next`) and to the real `cz bump --changelog --gpg-sign`, so what is predicted is what is cut. |
| `just bump 0.28.2` | An exact version, passed to cz as its manual version. |

A version together with flags is refused. The resolved version and any operator overrides are
printed before anything changes (`cz overrides (operator): --increment PATCH`).
`just bump-preview [flags]` shows the same prediction read-only.

## Releasing from a hive whose main frames push continuously (bh-ox5obz)

A hive in shared integration mode (`work.integration.mode: shared` under the `open` write policy;
the same predicate the shared land uses, failing closed to "not shared") keeps `main` on origin,
pushed by every frame. A release from a stale or diverged local `main` would go out over commits
other frames pushed. So `bh release preflight` (the first step of `just bump`) and `just release`
(just before its push) FETCH `origin/main` first, through the shared land's one remote helper
(`work.push_remote`, never `upstream`), and compare it with the local tip:

| origin/main vs local `main` (before the bump) | Result |
|---|---|
| fetch fails | refuse: origin cannot be verified; nothing is pushed |
| equal | proceed: bump, then ONE `git push --atomic origin main refs/tags/vX.Y.Z` |
| origin ahead (local is an ancestor) | refuse: fast-forward local `main` (`git merge --ff-only origin/main`), re-attest (`just attest`), re-run |
| diverged | refuse: land the local commits through `bh work`, fast-forward, re-run |
| local ahead by non-bump commits | refuse: unpushed landed work must reach origin through the shared land (`bh work merge`) first |
| local ahead by the release's own `bump:` commit only | proceed (a re-run after a failed push) |

If origin moves between the preflight and the push, the atomic push is rejected as
non-fast-forward and NOTHING leaves, neither `main` nor the tag. `scripts/push-main.sh` says so,
never forces and never retries; the bump is still local, so `bh release recover` undoes it, then
fast-forward, re-attest the new tip and bump again. With origin equal to the local tip, the push
carries only the bump/changelog commit and the tag. Attestation is keyed on the exact tree, so a
verdict for the old tip never covers a moved one: after the fast-forward `just attest` runs the
gate again.

`just release ... remote=X` is refused in shared mode when X differs from `work.push_remote`: the
check verified that remote, not X. The preflight check inside `just bump` needs the INSTALLED `bh`
to include this change (an older one skips it, with no error); `just release` always runs the check
from this tree before the push, whatever `bh` is installed.

A hive NOT in shared mode is unchanged: nothing is fetched, and local `main` ahead of origin by
many landed commits is the normal hold-main flow. The `just release` check runs this tree's
`scripts/release_origin_check.py <hive>` (exit 0 clear, 1 refused); it is not a `bh` verb.

## Proving main's tip remotely before the bump (`release-exact`, bh-9booql)

Trust ADR Amendment RX (`docs/design/remote-verdict-trust-adr.md`), step 1 (preflight-only).
Off by default: nothing below happens unless a routed `gh-actions` entry with `dispatch:
main-with-input` lists `release-exact` in its `work.validation_trust` `shadow_at` or `accept_at`.
With it configured nowhere, `bh release attest`, `bh release preflight` and `just bump` behave
exactly as before.

| Step | What runs |
|---|---|
| `just remote-attest` | Main's tip R goes out as a `release-exact` run under the release label `release-<12 hex of R>`, every release key, `gate` or `shadow` by the config; the gate runs are waited on. An accepted key is kept in the attested store, never in the local ledger or a marker. Then every release key still without a proof runs locally, as `just attest` would. Refused, with nothing sent, unless `release-exact` is configured and HEAD is main's tip. |
| `just bump` (preflight) | With `release-exact` in an `accept`-mode entry's `accept_at` and the hive on the local, `relaxed`, unshared land path (R5), a key with no local verdict is satisfied by an accepted `release-exact` attestation of R, re-verified now (TTL, pins and allow-lists re-read). The output names each key's source. A key outside `accept_keys`, an expired TTL or a removed pin refuses and names the key. A commit that is not main's tip reads the local ledger only. |
| `just bump` (bump tree B) | B's own `release-exact` run is fired in the background (evidence only, RX.7). When the column is accepted, B's local gate also moves to the background as a keys-path `attest --if-needed` that carries from R where R has a local verdict and runs every other release key on B. That is new: the old background gate ran the full legacy command. `just release` waits on it as before. |

Under step 1 the pre-push hook, `bh release await`, `bh release preview`, the bump-parent check
and every land stay at the `finish` column and read the local ledger only: the last local check
before publication remains. `remote-attest` is a script for now, not `bh release attest
--remote`, because a new flag changes the published operation catalog. It is not named
`attest-remote`, because every `attest-*` recipe is an attest key.
`scripts/release_attest_remote.py <rev> --no-local` is its shadow-only mode (dispatch and ingest,
no local run). Adding the column to `shadow_at`, the shadow bar (X1-X10), moving it to `accept_at`
and rollback are in the [release-exact runbook](runbooks/release-exact.md).

## Step 2: the release push reads B's `release-exact` proof (bh-qe5hk5.4)

Trust ADR Amendment RX, RX.6. Its own switch, off by default and separate from step 1:
`release_push: true` on the `work.validation_trust` entry. The config refuses it unless that entry
is in `mode: accept` with `release-exact` in `accept_at` (step 1). Every entry accepting
`release-exact` must set it, or step 2 stays off for the hive. The operator sets it only once the
step 2 bar (RX.8, X8-X10) is met, and accepts RX.9's step 2 residual by doing so: for an accepted
key, no local run happens before `main` and the tag leave the factory.

| Step | What runs under step 2 |
|---|---|
| `just bump` (bump tree B) | B's own `release-exact` run is fired in the background, as under step 1, with a small run record beside its log (pid, host, commit; no verdict). B's local gate does **not** run now. If the remote run cannot start, step 1's background local gate runs instead. |
| `just release` (before the push) | `scripts/release_push_gate.py prepare <tag>` waits for B's remote run, then reads B's release profile: a key with no local verdict stands on an accepted `release-exact` attestation of B, re-verified now. Any key not accepted, red, advisory, expired or unverifiable runs locally on B (a key the release receipt marks unaffected carries from R where R has a local verdict). A local red outvotes a remote green. Green: it writes the release-push record and the push goes ahead. Still unproven: exit 5, and the release stops before anything leaves. |
| the pre-push hook | Only for a push that carries exactly one tag beside `main` while the release-push record exists: `scripts/release_push_gate.py hook <B> <tag>` re-checks the switch, the record (this B, this tag, this host), that the tag names main's tip, and every attestation, offline. Green skips the local gate; anything else runs it, unchanged. No key runs and nothing remote is asked inside the push. |
| `bh release await` | For main's tip under step 2, also reads B's `release-exact` attestations. |

How the hook tells the release push from an ordinary push is RX.6's open design point. Here it is
both signals: the tag ref on the hook's stdin and the release-push record that only `just
release` writes. The record lives in `<git-common-dir>/bh/release/release-push.json`. It holds no
verdict and no remote result. Remote results are never written to the local ledger. A hive whose
`push-main` profile selects a key its `release` profile does not keeps today's push gate.

**Step 2 off** (the switch absent or false): `prepare` prints nothing and exits 4 and writes no
record, so the release push meets today's local hook. A record left behind from before a rollback
can still bring a tagged push to the hook's step 2 read, which re-checks the switch, finds it off
and falls through to today's local gate. **Rollback** (RX.10): remove `release_push`. A release in
flight then meets the local gate at the push (the hook's miss path), and `bh release await` reads
the local ledger only again. Step 1 stays as configured.

## Exact-version rule

The version must be an immediate successor of the current version (PEP 440, as the repo's
`version_scheme`). No escape hatch: skipping a range is out of scope.

- From a final `X.Y.Z`: the next patch, minor or major, or the first pre-release (`a0`, `b0`,
  `rc0`) of one of those.
- From a pre-release: its base final release, the next number of the same kind, or the first of a
  later kind (`a` then `b` then `rc`).
- Refused, listing the allowed successors: equal or lower versions, skipped versions, malformed or
  non-canonical versions, a `v` prefix, and a version whose local tag already exists.

## Release gates take priority on the validation broker (bh-2kptjs)

Heavy validation work queues on the broker, which admits by priority class (critical path, then
check/submit, then merge/land, then background; [validation broker
ADR](design/validation-broker-adr.md)). Release work is the `critical-path` class, so with other
heavy holders queued a release gate is admitted next, not in arrival order. No new lock was added:
this reuses the broker's `PriorityClass` (`engine: local`; the default slots engine has no classes
and admits first come first served).

- **Automatic.** A gate run in phase `release`, `push-main`, `bump`, `attest` or `release-exact`
  is `critical-path` (the pre-push `push-main` gate and the `bh release` gates use these phases).
  The `just attest`, `just remote-attest` and `just bump` recipes also export
  `BH_VALIDATION_RELEASE=1`, so the attest keys they start inherit the class.
- **A release's finishes and hand-run gates.** Export `BH_VALIDATION_RELEASE=1` (`1`, `true`,
  `yes` or `on`; anything else is ignored) in the session that runs `bh work finish`, `bh release
  attest` or a full suite for the release. The gate's key group (`CheckoutKeyRunner.run_group`, the
  path finish, attest and push-main use) and the native full-suite recipe read it from that
  process's environment, so every gate it starts is lifted, whatever its phase. Unset it afterwards.
  A gate started by another process (a daemon, another shell) does not see your export.
- It only reorders the queue: it never preempts a running holder.

## Refused cz flags

Flags that skip or change the single signed release commit, the changelog, the tag or the
release-files check: `--dry-run`, `--files-only`, `--version-files-only`, `--no-verify`,
`--changelog-to-stdout`, `--get-next`, `--tag-format`, `-h/--help` (also by unambiguous prefix),
and any bare positional (a manual version) among the flags.

## One version for the wheel and the crate

The release commit moves four version carriers together: `pyproject.toml` (the wheel), the Cargo
workspace version in `Cargo.toml` (commitizen `version_files`), `Cargo.lock` (refreshed offline
by the `pre_bump_hooks` script, `cargo update -p beadhive --offline`) and `uv.lock`. The crate
embeds `CARGO_PKG_VERSION` as the payload version it installs and accepts, so it builds from its
own manifest. `scripts/sync-shim-version.py --check` runs in `just architecture-structural-check`
(attest key `architecture-contracts`) and fails if pyproject, Cargo.toml, Cargo.lock or a `v*`
tag on HEAD disagree, or if the wire index `latest` is deprecated, has no catalog, or differs from
the wire release a built crate embeds (`--embedded-wire`).

## Vendored crate inputs and publishing the crate (bh-ajspqt)

`cargo package` / `cargo publish` build from a tarball of `crates/beadhive` alone, but `build.rs`
reads five repo files outside it. They are vendored under `crates/beadhive/vendor/`, and
`build.rs` prefers those copies:

| vendored copy | repo source |
|---|---|
| `vendor/wire/index.json` | `docs/schemas/wire/index.json` |
| `vendor/wire/v<latest>/operation-catalog-v1.json` | `docs/schemas/wire/v<latest>/operation-catalog-v1.json` |
| `vendor/wire/v<latest>/operation-catalog-v1.schema.json` | `docs/schemas/wire/v<latest>/operation-catalog-v1.schema.json` |
| `vendor/native-owned.json` | `tests/oracle/native-owned.json` |
| `vendor/native-audit.ndjson` | `tests/oracle/native-audit.ndjson` |

(The payload version is `CARGO_PKG_VERSION`, and `uv-pin.json` already lives in the crate.)
`scripts/sync-crate-vendor.py --check` runs in `just architecture-structural-check` and fails on a
missing or differing copy, or a stale vendored catalog. **Run `python3 scripts/sync-crate-vendor.py
--sync` and commit the result whenever a wire release lands (it changes `index.json` and
`latest`) or `native-owned.json` or `native-audit.ndjson` changes**; the check tells you when you forgot.

Two forms of the crates.io dry run, neither of which can publish:

- **Local:** `just rust-package` runs the sync check and `cargo package -p beadhive
  --locked`, which also builds the tarball. It works with the repo's `publish = false`.
- **Release workflow:** the `crate-dry-run` job runs on every `v*` tag and every rehearsal, with
  `contents: read`, no registry token and no environment. `cargo publish` refuses `publish = false`
  even with `--dry-run`, so the job first patches its own ephemeral checkout to `publish =
  ["crates-io"]` (a guarded `sed` that fails if the line is absent or the patch did not apply),
  then runs the literal `cargo publish --dry-run -p beadhive --locked --allow-dirty`. It aborts
  before upload. `publish` (PyPI) `needs` it, so a drifted crate blocks the release.

The repo manifest keeps `publish = false`, and the workflow has no real crates.io publish.

**Operator note, 2026-12-03: no crates.io publish until a significant share of the Rust port is
validated.** When that call comes (operator only; `beadhive` is the only crate name), set
`publish = ["crates-io"]` in `crates/beadhive/Cargo.toml` in the release commit and publish with
the operator's credentials (name, ownership and Trusted Publishing: bh-infra-pyb).

## Cargo workspace and artifacts (bh-3f1xw5)

`bh release preview` reads `[project] version` and the Cargo `[workspace.package]` version and
reports both. A mismatch is the one thing the preview refuses (exit 1, after every line is
printed); a tree with no Cargo workspace reports "pyproject only". It also lists the files a
release of that version publishes (ADR A12): the pure wheel, one platform wheel per target
(x86_64 and aarch64 Linux manylinux, aarch64 macOS), the sdist, the standalone shim archives,
their shell installer, the checksum list and one Homebrew bottle per target.
`release_artifacts.expected_artifacts(version)` is that list. `bh release recover` and the
release-metadata carry-forward both treat `Cargo.toml` and `Cargo.lock` as release files, and
the carry-forward only when the bump moved nothing but the version in them.

## What the tag builds, and how to rehearse it (bh-lnjw6p)

`.github/workflows/release.yml` builds every family from the tag in one run (ADR A6, A12):

- `build`: `sync-mcp-version.py --check` and `sync-shim-version.py --check`, then the pure
  wheel and the sdist (hatchling, once), `twine check --strict` and the existing smokes.
- `shim-build` on `ubuntu-24.04`, `ubuntu-24.04-arm` and `macos-15`: `dist build` of the Rust
  `bh` (Linux inside `quay.io/pypa/manylinux_2_34_<arch>` pinned by digest, through
  `scripts/manylinux-run.sh`, because a glibc 2.39 host build needs `GLIBC_2.39`), the pure wheel
  repacked into that target's platform wheel (`scripts/platform-wheel.py`), `auditwheel show`
  on Linux, `twine check --strict`, and `scripts/wheel-smoke.py` (`uv tool install` of the
  platform and the pure wheel, parity of the read commands).
- `shim-global`: cargo-dist's `beadhive-installer.sh` and `sha256.sum`, refused unless the
  installer pins every archive and `sha256.sum` names exactly the three archives
  (`source-tarball = false`). `sha256.sum` never lists the installer: a user verifies the
  installer itself with `gh attestation verify beadhive-installer.sh --repo beadhive/beadhive
  --source-ref refs/tags/v<version>`. `shim-smoke` runs that installer on each runner from a
  loopback server, then the standalone `bh` with a `PATH` uv (>= 0.12.1), its payload taken from
  the just-built wheels. The installer puts `bh` in `~/.beadhive/bin` (operator, 2026-12-03);
  `BEADHIVE_INSTALL_DIR=<dir>` overrides it and installs flat, as `<dir>/bh` (no `bin/` below
  it).
- `shim-bottles` repacks each archive into its Homebrew bottle on one Linux runner
  (`scripts/brew-bottle.py`; tags `x86_64_linux`, `arm64_linux`, `arm64_sonoma`, cellar
  `:any_skip_relocation`), and writes the formula data: the version, the bottles' `root_url`
  (this tag's GitHub Release) and hashes, the checksum list, and each archive. `manifest` refuses
  unless `sha256.sum` lists each archive with the hash its bottle was made from.
- `attest-artifacts` gives all thirteen files build provenance (`scripts/release-assets.py check`
  first), and `verify` runs `gh attestation verify --source-ref "$GITHUB_REF"` on each. Users
  verify a release asset with `--source-ref refs/tags/v<version>`, so a rehearsal's
  attestations never pass as a release's.
- `publish` needs all of the above, so a tag ships every family or none; then
  `github-release` (archives, installer, checksum list, bottles: 8 assets), the release-manifest
  `attest` (pure wheel), `mcp-registry`, `homebrew-tap` and `latest`. `homebrew-tap` also needs
  `github-release`, because the formula pours the bottles from it: it dispatches
  `beadhive-release` to `beadhive/homebrew-tap` with the formula data as the payload (read from
  the `shim-bottles` artifact through a file), and the tap's `bump.yml` renders the formula.

**Homebrew notes (bh-3tjsnq).**

- The formula (in `beadhive/homebrew-tap`) pours the STANDALONE shim and declares `depends_on
  "uv"`; the first `bh` of each version installs the payload with brew's uv. Nothing is built or
  bottled in the tap. macOS is arm64 only; `arm64_sonoma` pours on Sonoma and every later
  release, and an older Apple Silicon Mac installs the same binary from the archive.
- The Linux bottles need host glibc 2.34 or newer, the same floor as the archives (built in
  `manylinux_2_34`).
- Users upgrading from the old from-source virtualenv formula (0.16.3) are left with its build
  and runtime dependencies (`python@3.13`, `rust`, `openssl@3`, `libyaml`) as orphans;
  `brew autoremove` clears them.
- Follow-up, not done for speed: a per-runner bottle-POUR smoke in `shim-smoke`. The repack and
  pour were proved locally on bh-3tjsnq (Homebrew 7.0.18, Linux x86_64); how the tap tests and
  lands a bump PR is the tap's process (an operator decision).

**Rehearsal.** A push to a `release-rehearsal/**` branch, or `gh workflow run release.yml --ref
<ref>` (its `rehearsal` input defaults to true), runs every build, attest, verify and smoke job
and publishes nothing: `publish` runs only for a `v*` tag pushed, or dispatched with
`rehearsal=false`, and every publishing job needs it. A rehearsal's attestations are real public
Sigstore entries; the HQ release catalog ignores them (it requires `refs/tags/v<version>` and the
release-manifest predicate).

**When a job after `publish` fails.** Once `publish` is green, PyPI has the files and the version
cannot be uploaded again. If `github-release`, `attest`, `mcp-registry`, `homebrew-tap` or
`latest` fails, fix the cause (a token, a transient API error) and use **Re-run failed jobs** on
that same run (`gh run rerun <run-id> --repo beadhive/beadhive --failed`): the re-run reuses the
run's checked artifacts (kept 7 days) and `publish` is not repeated. Do NOT re-dispatch the
workflow with `rehearsal=false` for the tag: a fresh run rebuilds everything and then fails at
`publish`, because the upload has no skip-existing and PyPI refuses the existing files, so the
jobs after it never run. `github-release` refreshes the assets of an existing release with
`--clobber`; `attest` signs the release manifest again over the same pure wheel.
