# The seed workflow: the leg cache's signed seed

[`validate-seed.yml`](../../.github/workflows/validate-seed.yml) (bh-17yfzl, molecule
bh-00n4zk) builds the rust key's compile cache from `main`'s own tree, saves it under the legs'
exact key, and has a separate job sign a manifest of it. It is the seeding run that condition 9 of
the [remote-verdict trust ADR](../design/remote-verdict-trust-adr.md) presupposes and Amendment
LC, LC.1, defines:

> Only a run of the seed workflow, dispatched on `refs/heads/main` with no candidate input,
> building the tree it checked out, may produce a seed. Its build job holds no `id-token`; a
> separate signing job that checks out and runs nothing signs a manifest `{cache_key,
> content_digest, tree, toolchain_digest, lock_digest}` under `seed_identity` and the seed
> predicate type. `seed_identity` equal to `identity` stays refused. The seed workflow is the only
> workflow that declares `cache-mode: write`.

A seed counts for nothing on its own. A leg restores it only after verifying it, and only when
the dispatch carries the trust entry's `seed_identity` ([below](#the-legs-verified-restore-lc2));
until the operator publishes `seed_identity`, every leg runs as before (cold, `none`).

## Operator runbook: enable, refresh, verify, rollback

This is the one operator-facing checklist for the seeded leg cache; the sections below are the
reference it points into. Every step that changes a setting, variable, secret, pin, allow-list or
fleet config is the **operator's**: agents prepare the values and the commands, never apply them.
`BH_VALIDATE_LEG_CACHE` stays off throughout; the seed path does not use it.

### Enable (operator)

Do these in order; skip none:

1. A release that ships `validate-seed.yml` (with the key subject) is out, and every reader (every
   host and frame that verifies verdicts or sends dispatches) runs a release that knows the
   `seed_identity` pin, so none refuses the config as an unknown key (the pins model rejects
   unknown fields).
2. The release's validator digest is allow-listed ([below](#the-allow-list-at-the-tag-step)).
3. A seed exists: dispatch it after the release push ([Refresh](#refresh-after-each-release-push))
   and check both `sign` jobs signed (`seed-lint` / `seed-test` artifacts present).
4. From xeno-mac, read the `gh-actions` entry first and confirm that `pins.trusted_root_sha256`
   is already set (read it; never set it here). Then publish only `pins.seed_identity` (fleet sets
   need the SQL route):

   ```sh
   BH_HQ_ROUTE=sql bh config set --scope fleet work.validation_trust.gh-actions.pins.seed_identity \
     'https://github.com/beadhive/beadhive/.github/workflows/validate-seed.yml@refs/heads/main'
   bh config validate
   ```

   `seed_identity` must not equal `pins.identity` and must name exactly `refs/heads/main`.
   `seed_trusted_root_sha256` is not a config key: it is only the `validate-dispatch.yml` input
   name, which the client fills from the existing `pins.trusted_root_sha256`.

### Refresh after each release push

After `just release` pushes the bump commit and its tag, dispatch the seed on `main`, never with
an input:

```sh
gh workflow run validate-seed.yml --ref main
```

An entry cannot be overwritten: a re-dispatch with an unchanged key builds and saves nothing. To
reseed a key, delete its entry first (`gh cache delete <key> --ref refs/heads/main`), then
dispatch. Detail: [Cadence](#cadence-after-each-release-push).

### Verify

- A leg's document records `cache_mode` `restore-verified` and
  `cache_entry=<key>=<manifest_sha256>` (the sha256 of the seed manifest's canonical bytes). Legs 2
  and 3 (rust-lint, rust-test) should show it; a refused or unverifiable seed shows `none`, never
  red ([Fallback](#the-legs-verified-restore-lc2)).
- The key's attestation lists `restore-verified` with two manifests (lint and test).
- The post-release measurement (rust test-leg time before and after, expected about 98 s faster)
  is tracked by **bh-ua74zy**; follow [Measured](#measured-deferred-until-the-seed-workflow-is-on-main).

### Rollback (LC.5)

Either, whichever is faster:

- Remove `seed_identity` (operator, same SQL route as enable). Dispatches stop sending it, every
  leg runs cold and records `none`, and stored `restore-verified` records stop counting at their
  next re-verification.
- Stop dispatching the seed workflow. Legs go cold once its entries are evicted, or at once if
  deleted (`gh cache delete <key> --ref refs/heads/main`).

### The allow-list-at-the-tag step

Required after **every** release that touches a validator path: `.github/workflows/validate-dispatch.yml`,
`.github/actions/validate-setup/*`, or any file in `VALIDATOR_TOOLING_PATHS`
(`src/beadhive/modules/work/domain/validator_digest.py`), including `scripts/validate_runner.py`,
`scripts/validate_leg_seed.py`, `scripts/validate_seed.py` and
`src/beadhive/bootstrap/remote_validation.py`. `validate-seed.yml` itself is not in the set. The
digest depends only on blob ids, so compute it **at the release tag**, never at a branch
(a branch tip can move or differ from what shipped):

```sh
git fetch origin --tags
TAG=v<version>
uv run python -c "from beadhive.modules.work.application.validator_digest import validator_digest; print(validator_digest('$TAG', workflow='.github/workflows/validate-dispatch.yml').digest)"
OLD_TAG=v<version>   # the release tag whose validator digest is already allow-listed
uv run python -c "from beadhive.modules.work.domain.validator_digest import validator_paths; print('\n'.join(validator_paths('.github/workflows/validate-dispatch.yml')))" \
  | xargs git diff "$OLD_TAG" "$TAG" --
```

The path list comes from `validator_paths()`, so the review covers the whole set: every
`src/beadhive/**` file in `VALIDATOR_TOOLING_PATHS` (such as `remote_validation.py` and
`remote_attestation_writer.py`), `.github/workflows/validate-git.yml`, the workflow itself, the
setup action and the scripts, not a hand-kept subset.

Hand the operator an **additive** set: read the current list
(`bh config get work.validation_trust.gh-actions.validator_digests --scope fleet`), then give back
every digest to keep plus the new one, because the list is replaced whole:

```sh
bh config set --scope fleet work.validation_trust.gh-actions.validator_digests \
  '["<old digest>","<new digest>"]' --json
```

The Mac confirms the digest against the tag before setting it, and after setting, a verifier run
must say `verified` and `bh doctor --json | jq '.validation_routing.scopes[].backends[].trust.validator_digests'`
counts it. The full numbered procedure (including checking a signed attestation's digest) is in
the [allow-list runbook](validator-digest-allow-list.md); do not restate it elsewhere.

## What a run does

| Job | Holds | Does |
|---|---|---|
| `guard` | `contents: read` | Runs only for a dispatch on `main` (every job's `if:` checks the ref and the event). `scripts/validate_seed.py guard` refuses any other ref, any event but `workflow_dispatch`, any input in the event payload, a commit that is not the workflow's own and a workflow file that is not `validate-seed.yml`. |
| `build` (rust-lint, rust-test) | `contents: read`, `actions: read`, `cache-mode: write`; **no `id-token`** | Checks out `main`'s commit as `tooling/` and `candidate/` (the legs' layout, so cargo records the legs' paths), finds the leg that runs the leaf (the legs' own rule), computes that leg's exact key (`validate_runner.py cache-key`). If no entry holds the key yet, it runs that leg exactly as a candidate's run would (`validate_runner.py leg`), refuses a red leg, computes the content digest of the cache paths with the validator's own script (`validate_runner.py content-digest`), saves them under the key, checks the save made exactly that one entry, and uploads the manifest as data. |
| `sign` (lint, test) | `id-token: write`, `attestations: write`; `cache-mode: none` | Checks out nothing, builds nothing, runs nothing from the tree. Downloads the manifest **by the id** the build job bound to its own output, checks its shape, its canonical form and that its `tree` is this run's commit's (through the API, with `gh` and `jq`), and signs it with GitHub's attestation action. |

The attestation has two subjects, both named the cache key: `sha256:<content_digest>`, and the
sha256 of the cache key's own ASCII bytes (the **key subject**, bh-envkyx), with predicate type
`https://beadhive.ai/attestation/validation-seed/v1` (its own, never the verdicts' SLSA
provenance) and predicate = the manifest. It is stored in the repository's attestations, where
a leg finds it by the key subject before it restores anything, and uploaded with the manifest as
the run's `seed-lint` / `seed-test` artifacts. `manifest_sha256` is the sha256 of the
manifest's canonical bytes (sorted keys, no whitespace, no trailing newline), which is also the
file's sha256.

The **content digest** covers the four cache paths in order (`candidate/target`,
`~/.cargo/registry/index`, `~/.cargo/registry/cache`, `~/.cargo/git/db`): per path, whether it is
absent or a directory, then every entry sorted by relative path, with a regular file's executable
bit, size, mtime in whole seconds and content sha256, a symlink's link text and every directory.
The mtime is content because cargo's freshness reads it. A leg recomputes it with the same
script after a restore (LC.2), so the two sides cannot disagree on the rule.

## Cadence: after each release push

A dispatch on `main` builds GitHub's `main`, so a seed reflects the last **pushed** `main`. With
pushes held until a release, refresh the seed **after each release push**, once `just release`
has pushed the bump commit and its tag:

```sh
gh workflow run validate-seed.yml --ref main
```

Nothing else may dispatch it, and never with an input (it declares none; GitHub refuses one). The
key changes when `Cargo.lock` or the toolchain does, which in practice is the release's bump
commit, so a seed taken at the push matches every candidate until the next local bump; candidates
between a local bump and its push miss the key and run cold, which is valid. A re-dispatch with
an unchanged key finds the entry and builds, saves and signs nothing (an entry is immutable). To
reseed a key, delete its entry first (`gh cache delete <key> --ref refs/heads/main`).

## The operator's config: `seed_identity`

The fleet publish is the operator's. The shape, under the existing `gh-actions` trust entry's
pins:

```yaml
work:
  validation_trust:
    gh-actions:
      pins:
        seed_identity: https://github.com/beadhive/beadhive/.github/workflows/validate-seed.yml@refs/heads/main
```

`bh config validate` refuses a `seed_identity` equal to `pins.identity` (the verdict signer's), or
one that does not name exactly one ref, `refs/heads/main`. The entry's `pins.trusted_root_sha256`
must be set too: dispatches send both. Publish it only after `validate-seed.yml` (with the key
subject) is on `main` (a release) and a seed has been shown; an empty value (the default) means
the legs never restore a seed and only cache `none` qualifies.

**Rollback (LC.5):** remove `seed_identity`: dispatches stop sending it, every leg runs cold and
records `none`, and every stored `restore-verified` record stops counting at its next
re-verification. Stopping the seed workflow alone also ends in cold legs once its entries are
evicted (or deleted with `gh cache delete <key> --ref refs/heads/main`).

## The legs' verified restore (LC.2)

`validate-dispatch.yml` takes two optional inputs, `seed_identity` and `seed_trusted_root_sha256`
(filled from `pins.seed_identity` and `pins.trusted_root_sha256`). The client sends them only
when the trust entry pins both (and the trust section has no
problem); a dispatch without them is byte for byte what it was. With them, each rust leg, after
the validator's setup and its exact key (`validate_runner.py cache-key`), runs
`scripts/validate_leg_seed.py` from the tooling checkout, before the leg runs any candidate
code of its own:

| Step | When | Does |
|---|---|---|
| `seed` (`prepare`) | before the restore | Refuses unless `seed_identity` is exactly `https://github.com/<repo>/.github/workflows/validate-seed.yml@refs/heads/main`; fetches `gh attestation trusted-root` and refuses it unless its sha256 is `seed_trusted_root_sha256`; runs `gh attestation verify` on a file holding the cache key's bytes (the key subject) under that root with `--cert-identity <seed_identity>`, `--source-ref refs/heads/main`, the seed predicate type and `--deny-self-hosted-runners`, and re-checks the result itself (both subjects, a valid canonical manifest whose key, toolchain and lock digests are the leg's, the certificate's identity, ref, trigger and runner); then lists the default branch's cache entries and requires exactly one entry with the key, created within six hours before that seed's transparency-log time. Only then `restore=true`: it wipes the four cache paths and outputs the seed's `content_digest` and `manifest_sha256`. |
| `restore` | only on `restore=true` | `actions/cache/restore`, exact key, `continue-on-error`. |
| `cache-mode` (`settle`) | straight after the restore | `restore-verified` only for an exact hit whose recomputed content digest (`validate_runner.content_digest`, the seed's rule) is the seed's; it records `cache_entry=<key>=<manifest_sha256>`, which the leg writes into its document and the attestation carries as the shard's `manifests`. Anything else wipes the four paths and records `none`. |

The leg job holds `actions: read` (the cache listing; the setup action's download of the
validator's git, amendment GP, uses it too) and `attestations: read` (the seed's attestation),
and the job's token is passed only to those two validator steps. `GITHUB_TOKEN` is job-scoped
and read-only, so unfenced candidate code could in principle recover it from the runner; that
is harmless because its scopes are read-only on a public repo.
Why the entry check: the
restore action extracts with `tar -P`, so an archive planted under the key could write outside
the cache paths; an entry that is not the one the seed run itself saved is never downloaded.

**Fallback (spike Recommendation 6): cold, never red.** A refused or unverifiable seed, a
different trusted root, no entry, an unreachable attestation or cache service (including the
cache service's HTTP 200 `ok:false` denial, which the action reports as a miss), a failed or
partial extraction (which can leave files and still report success) and a digest mismatch all
end the same way: the four paths are wiped and the leg runs cold with `none`. A crashed verifier
does too: the workflow then records `restore=false`, or wipes the paths itself and records
`none`.

**Nothing else writes under the four paths first.** `validate-setup` installs cargo-deny as a
prebuilt archive into `/opt/bh-validate/bin`, rustup toolchains into `~/.rustup`, and runs the
candidate's `uv sync` in the validator's fence with a tmpfs `HOME`; and the verified path wipes
the four paths immediately before the restore and digests them immediately after it, so
nothing written earlier can enter the digest.

**What counts (LC.3).** The verifier's `cache` check counts `none` and `restore-verified` with at
least one recorded manifest digest, the latter only while the entry pins `seed_identity`; `save`
and `restore-unverified` stay advisory. Without `seed_identity` the leg is exactly today's:
`BH_VALIDATE_LEG_CACHE` (off) governs the advisory, unverified restore as before.

## Residual: incremental state (LC.4), and the `CARGO_INCREMENTAL=0` switch

A restored seed carries cargo's incremental state from `main`'s build, so a compiler or cargo
incremental bug could make a warm build differ from a cold one. The seed is trusted code, so this
is an accuracy risk, not a poisoning path, and a cold run of the same tree (`none`) is the
tie-breaker. To remove it at the cost of a smaller gain, set `CARGO_INCREMENTAL: "0"` in the
workflow-level `env:` of **both** `validate-seed.yml` and `validate-dispatch.yml` in one change
(a validator change: allow-list the new digest), then reseed: delete the existing entries
(`gh cache delete <key> --ref refs/heads/main`) and dispatch the seed workflow. The cache key
does not carry the setting, so a seed built with incremental state on stays restorable until it
is deleted; it stays correct, only larger.

## Measured: DEFERRED until the seed workflow is on `main`

The acceptance row "one probe run after the seed exists: rust test-leg time before/after" cannot
run before `validate-seed.yml` (with the key subject) ships in a release: a seed may only be
built by a dispatch on `main`. It is **deferred, not passed**. After that release:

1. Dispatch the seed after the release push (`gh workflow run validate-seed.yml --ref main`), and
   check both `sign` jobs signed (`seed-lint` / `seed-test` artifacts present).
2. **Before**: route one rust-only bead (no `seed_identity` published yet) and record the run id
   and the `rust-leg-3-of-5` job's duration (`gh run view <id> --json jobs --jq '.jobs[] |
   select(.name == "rust-leg-3-of-5") | [.startedAt, .completedAt]'`) and its leg document's
   `wall_seconds` and `cache_mode` (`none`).
3. The operator publishes `pins.seed_identity` (and checks `pins.trusted_root_sha256`).
4. **After**: route the same bead's tree again and record the same fields; expect `cache_mode`
   `restore-verified` on legs 2 and 3 (rust-lint and rust-test) with a `manifest_sha256`, and
   the key's attestation `restore-verified` with two manifests.
5. Record both run ids and times on bh-ua74zy, the bead that tracks this measurement (through
   a file, never bead text in a double-quoted shell string). Expected: the test leg about 98 s
   faster net (spike E4).

## The validator digest

`validate_runner.py` gained `content-digest` and two `cache-key` outputs (bh-17yfzl), and the
legs' seed verifier, `scripts/validate_leg_seed.py`, with the manifest rules it loads from
`scripts/validate_seed.py`, joined the validator path set (bh-envkyx); the leg job and its
inputs changed too. Each rotates the validator digest. Allow-list the new digest from the release
tag that carries it, per the [allow-list runbook](validator-digest-allow-list.md); compute it at
that tag, not from a bead branch. The seed workflow file is not in the set: the seed's trust is
`seed_identity`, a workflow on `main`.

## The guard probe

The seed workflow cannot be dispatched anywhere until it is on `main`, and **must never be
dispatched on `main` to test it**. Its guards are tested by `tests/test_validate_seed.py` and by
this probe, which runs two copies of it on a throwaway ref and shows both guards refuse them:

| Run | How | Pass means |
|---|---|---|
| push | the copy written over `validate.yml`, whose push trigger covers `bh/validate/**`, narrowed to `bh/validate/seed-guard-probe-**` | the `probe` job is green: `guard`, `build` and `sign` were skipped by the workflow-level guard, the guard script refused the run naming the ref (and the event), and the ref has no cache entry |
| dispatch | the copy written over `shim-fidelity.yml` (a default-branch workflow whose dispatch trigger also takes no input: a dispatch needs the file on the default branch and runs the ref's copy), dispatched with `--ref` the probe ref | the same, with the event right and the ref (and workflow path) wrong |
| input | the same dispatch with an input | GitHub answers HTTP 422 and starts no run; a run it does start must be green like the others, its guard naming the input |

[`.github/probes/validate-seed/make_probe.py`](../../.github/probes/validate-seed/make_probe.py)
writes both copies: every seed job byte for byte, plus
[`probe-job.yml`](../../.github/probes/validate-seed/probe-job.yml). Use only a
`refs/heads/bh/validate/seed-guard-probe-*` ref; change no repository setting, variable, secret,
environment, trusted pin, allow-list or fleet config. Run it from a scratch worktree of the commit
that carries this runbook (`$BASE`), never from a bead's own worktree:

```sh
REF=refs/heads/bh/validate/seed-guard-probe-bh-17yfzl
BRANCH="${REF#refs/heads/}"
REPO="$PWD"
SCRATCH="$(mktemp -d)"
git worktree add --detach "$SCRATCH/probe" "$BASE"
cd "$SCRATCH/probe"
uv run python .github/probes/validate-seed/make_probe.py \
  --push .github/workflows/validate.yml --dispatch .github/workflows/shim-fidelity.yml
git commit -qam 'chore(probe): validate-seed guard probe (bh-17yfzl), throwaway'
git push origin "HEAD:$REF"                      # starts the push run
gh workflow run shim-fidelity.yml --ref "$BRANCH"      # the dispatch run
gh api -X POST "repos/{owner}/{repo}/actions/workflows/shim-fidelity.yml/dispatches" \
  -f ref="$BRANCH" -f "inputs[sha]=$(git rev-parse HEAD)"   # expect HTTP 422
gh run list --branch "$BRANCH" --json databaseId,event,conclusion,name
```

Both runs must conclude `success` (the `probe` job green, every seed job skipped). The probe
job's log prints the guard's refusal reasons (ref, event and workflow names only). Record the run
ids on the bead through a file, never bead text in a double-quoted shell string.

### Cleanup (always, green or red)

```sh
gh cache delete --all --ref "$REF"       # expect none to delete
gh cache list --ref "$REF"               # expect nothing
git push origin --delete "$REF"
git -C "$REPO" worktree remove --force "$SCRATCH/probe"
rm -rf "$SCRATCH"
```
