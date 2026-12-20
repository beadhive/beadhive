# Spike `bh-bqf3bh` — why bd 1.4.0 doctor errors on Repo Fingerprint for three stores

**Bead:** `bh-bqf3bh` · **Seat:** `dev/b540-fp` · **Type:** research-only (no product code)
**Feeds decision on:** the operator's go for the three `repo_id` rewrites in
[Recommendation](#recommendation); parent `bh-glo8e3`.

## Question

After the bd 1.3.4 → 1.4.0 cutover (2026-12-18), `bd doctor` reports `Repo Fingerprint` with
status `error` ("Database belongs to different repository") on the `beadhive-gateway` (`bh_gw`),
`dell-x-nvidia-hackathon` (`dxnvh`) and Factory HQ (`hq`) stores. What does the check compare,
why do these three differ, and what clears it? This spike does not ask whether the migration
damaged anything: the stored `repo_id` was the same before and after it.

## Method

Read-only throughout. Nothing was written to any store, and `bd` itself was not run against the
three stores, because a bd 1.4.0 read can write (it wakes expired defers; see
[UPGRADING.md](../UPGRADING.md#what-changes-for-users-after-the-migration)).

1. Read the check in the bd source (`cmd/bd/doctor/integrity.go`, `checkRepoFingerprintWithStore`
   and `classifyRepoFingerprint`; `internal/beads/fingerprint.go`) in the local
   `contrib/briancripe/beads` checkout, and confirmed the installed bd 1.4.0 binary
   (`/nix/store/…-beads-1.4.0/bin/bd`) carries the same messages.
2. Read each store's `metadata` table and its `dolt_history_metadata` / `dolt_log` /
   `dolt_commit_ancestors` with `SELECT` only, through a `dolt sql` client against the
   shared server (127.0.0.1:3308).
3. Recomputed fingerprints with a short script that copies bd's algorithm, validated against
   two healthy stores: `bh` stores `7fb8a813…` = hash of `github.com/beadhive/beadhive`, and
   `nvhack` stores `e5a4d903…` = hash of `github.com/briancripe/nvidia-hackathon`. Both match.
4. Hashed candidate origin URLs and checkout paths until each unexplained stored value matched
   one of them. Read each checkout's `git remote`, reflog and history. Checked the dxnvh rename
   with `gh api repos/ric03uec/dell-x-nvidia-hackathon`.

## Evidence

**What bd compares.** `repo_id` in the versioned `metadata` table is set at `bd init` to
`hex(sha256(canonical(remote.origin.url)))[:32]`. The canonical form is `host/owner/repo`, with
no scheme, user or `.git`. When the checkout has no `origin`, bd hashes the repo root path
instead. `bd doctor` recomputes the value from the checkout it runs in and compares it with the
stored one. When they differ and the current value comes from a remote, the status is
**error**. When the current value is a path hash, the status is only a warning (bd-46vla).
Because `repo_id` is versioned, it reaches every clone on push and pull.

| Store | Stored `repo_id` | What the stored value hashes | Current (checkout `origin`) | Why they differ |
|---|---|---|---|---|
| `bh_gw` | `63564f8b…` | `github.com/briancripe/beads`, the bd **fork** | `271b501d…` = `github.com/beadhive/beadhive-gateway` | Dolt commit `dlh9505m…` ("bd init", 2026-09-25 19:56:48 UTC, committer `beads`) re-initialised `bh_gw` on top of its existing history. It was run from the `briancripe/beads` fork checkout, so it stamped the fork's fingerprint and a fork-path `clone_id`. The `fork_beads` store holds the same `63564f8b…`. `_project_id` was not changed. The original value from the 2026-08-27 init was `271b501d…`, the correct one. The fork value has been on main since `dlvq139b…` ("recompute is_blocked after pull", 2026-10-01 08:37:58 UTC). |
| `dxnvh` | `04157b16…` | `github.com/ric03uec/dell-x-nvidia-hackathon` | `d1474aa0…` = `github.com/ric03uec/squidward` | The GitHub repo was **renamed**: the old name now resolves to `ric03uec/squidward`. The store was initialised on 2026-07-26 under the old name and its `repo_id` has never changed. The factory checkout was cloned on 2026-10-08 from the new URL. The store's Dolt remote and the hive's canonical id still use the old name. |
| `hq` | `5ba8ef5a…` | the **path** `/Users/brian/.ws/hq` | `2e41a351…` = `github.com/briancripe/beadhive-hq` | HQ was initialised on the Mac on 2026-07-03, when `bh` was still `ws` and HQ lived at `~/.ws/hq` (`config.hq_dir()` at `7764fbf5b`). The checkout had no `origin` then, so bd stored a path hash. `sync.remote` and the `origin` remote arrived on 2026-08-01 (`8601f3d`). Today's value comes from a remote, so the mismatch is an error rather than the path-hash warning. |

`bh` never reads or writes `repo_id` (`git grep` over `src/` and `crates/`), so the mismatch
does not affect any `bh` behaviour. Only `bd doctor` reports it. The stored values were the
same before and after the migration. The cutover surfaced them only because its runbook reads
each doctor check (UPGRADING.md, Phase 2 step 4).

## Verdict — **GO**

All three causes are known, they predate the cutover, and none of them is data damage. Each
one is cleared by stamping the canonical remote fingerprint once on the store's writer. bd's
own `bd migrate --update-repo-id` does that, and its new value matches every clone because
every clone uses the same `origin`.

## Recommendation

Each step needs the operator's go: each writes a hive store and pushes it to its remote. Run
each one on that store's writer, with the hive quiet. Read the dry run first, and do not run
the write if the dry run's `New:` value differs from the one listed. The dry run and the follow-up
`bd doctor --json` also open the store (a 1.4.0 open can wake expired defers), so they fall
under the same operator go.

```sh
# bh_gw — dry run New: 271b501d
bd -C /data/bees/beadhive/repos/github/beadhive/beadhive-gateway migrate --update-repo-id --dry-run
bd -C /data/bees/beadhive/repos/github/beadhive/beadhive-gateway migrate --update-repo-id --yes
# then publish with the hive's normal push (`bh bd dolt push` in that checkout)

# dxnvh — dry run New: d1474aa0
bd -C /data/bees/beadhive/repos/github/ric03uec/dell-x-nvidia-hackathon migrate --update-repo-id --dry-run
bd -C /data/bees/beadhive/repos/github/ric03uec/dell-x-nvidia-hackathon migrate --update-repo-id --yes
# then publish with the hive's normal push (`bh bd dolt push` in that checkout)

# hq — dry run New: 2e41a351
bd -C /home/bees/.beadhive/hq migrate --update-repo-id --dry-run
bd -C /home/bees/.beadhive/hq migrate --update-repo-id --yes
bh hq push
```

Afterwards, `bd -C <checkout> doctor --json` should report `Repo Fingerprint` as `ok`
(`Verified (<id>)`). Every other clone takes the new value on its next pull. A clone whose
`origin` still uses the old `dell-x-nvidia-hackathon` URL would then report the error itself,
so re-point it with `git remote set-url origin https://github.com/ric03uec/squidward.git`.

Leave alone: `bh_gw`'s `clone_id` (`7fb86d1a…`, also from the fork path) is not compared by
this check. Separate from this check, `dxnvh`'s Dolt remote and its hive id
(`github/ric03uec/dell-x-nvidia-hackathon`) still use the pre-rename name, which GitHub
redirects. Renaming the hive is a separate follow-up if it is wanted.
