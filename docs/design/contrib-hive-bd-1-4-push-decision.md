# Contrib-mode hive on bd 1.4.x — migrate locally, and when (if ever) to push

**Status:** proposed, awaiting operator decision · **Date:** 2026-12-20 · **Bead:** `bh-mos345`
(under `bh-glo8e3`) · **Related:** [dolt-server-mode-adr.md](dolt-server-mode-adr.md),
[`docs/BEADS-SYNC.md`](../BEADS-SYNC.md) (pull-only contribution hives),
[`docs/UPGRADING.md`](../UPGRADING.md) (the bd 1.4.0 cutover),
[`docs/spikes/bh-wu4iq3-bd-1-4-0-migration-rehearsal.md`](../spikes/bh-wu4iq3-bd-1-4-0-migration-rehearsal.md)

This document is a decision record only. It changes no product code and **no step in it was run
by the author**: the fork's `refs/dolt/data` was not read over the network, written or touched,
and the real store was not opened. Where a fact below could only be confirmed against the fork or
a live store, it is marked **unverified** and appears again as a check in the push runbook.

## Situation

`contrib/briancripe/beads` is the one hive still on bd's legacy **embedded** engine
(`.beads/metadata.json`: `dolt_mode: embedded`, `dolt_database: beads`). Its facts:

| Fact | Value |
|---|---|
| Registry shape | `kind: external`, `contribution: pull`, `upstream: gastownhall/beads` (`docs/BEADS-SYNC.md`) |
| Store config | `.beads/config.yaml`: `no-push: true`, `dolt.auto-push: false`, `sync.remote: git+https://github.com/briancripe/beads.git` |
| Git remotes | `origin` = the operator's fork (writable); `upstream` = `gastownhall/beads`, push disabled (`disabled://read-only`) |
| `beads.role` | `contributor` |
| Writer | the factory (sole local writer) |
| Local store | schema **v74** (2374 issues; fence 56/56) after the 2026-12-19 bd 1.4 migration; pre-migration backup `~/.beadhive/backups/bd140-premigrate-bd-20261219T220108Z` |
| Fork `refs/dolt/data` | schema **v66** (bd 1.3.x era) |

On 2026-12-19 the operator migrated locally and declined to push ("not sure we've fully modeled
contrib mode"). The hive is therefore one-way ahead of its only configured remote.

## What a push of v74 changes (and for whom)

The v66 to v74 migration is one-way (`UPGRADING.md`, "Read this first"). Once the fork's
`refs/dolt/data` holds v74:

- a **bd 1.3.x** binary refuses it by name (`database is at v74, binary knows up to v66`);
- a **bd 1.4.0** `dolt pull` or `bd bootstrap` of an *unmigrated* clone stops at the remote-migrate
  gate, so an existing v66 clone must pull with the old bd first, then switch;
- Gas City earlier than 1.5.2 cannot open it;
- rolling back is no longer local: every clone that has already fast-forwarded must be restored,
  because its next pull moves it forward again (`bh-wu4iq3` report, "After the push").

### Who else clones that store

Evidence in the repository only; nothing here was checked against GitHub.

- **Known:** the factory is the writer and the only clone the fleet registers. No other bh host
  (the Mac, the frames) registers `contrib/briancripe/beads` in any document in this repo.
  Frames "clone only" registered hives, so a frame would hold a replica only if the registry named
  it; it does not.
- **Not a shared contribution channel:** the fork's Dolt ref is *our* copy. `gastownhall/beads`
  keeps its own `refs/dolt/data`; nothing in bh publishes to it and `upstream` push is disabled.
  Pushing to the fork cannot change what upstream contributors bootstrap from.
- **Unverified:** whether anyone besides the operator's machines fetches the *fork's*
  `refs/dolt/data` (a public fork's refs are readable by anyone, but `bd bootstrap` reads the code
  origin, which for an ordinary clone is upstream, not the fork). Check before pushing: the
  operator's other machines, any CI that bootstraps from the fork, and any bd that has the fork
  as `sync.remote`.

**Reading:** the blast radius of a push is small and probably the operator alone, but it is not
proven, and the push is irreversible for any clone that fetches it before a rollback.

## Should `bh hive migrate-storage` come first?

No, and it cannot. Two independent reasons:

1. **It refuses on bd 1.4.x.** `bh hive migrate-storage` depends on `bd init --reinit-local`,
   which bd 1.4.0 refuses for a workspace that has a `project_id` and no database on the server
   (rehearsal report, item 17; pre-GO bead `bh-h4a82k.7` makes bh refuse by name). The store is
   already v74, which only bd 1.4.0 can open, so the verb has no path on this hive today.
2. **It is orthogonal to the push.** Storage mode is a local engine choice; both modes publish the
   same `refs/dolt/data`. `UPGRADING.md` states the same of the schema migration: it "closes when
   the designated migrator upgrades `bd`, not when it moves the store".

Moving to the shared server would still be the fleet's direction
(`dolt-server-mode-adr.md`), but it needs a bd-1.4 mechanism (backup and restore over the
connection, or a corrected `migrate-storage`) and is not a prerequisite for deciding the push.
Do it **after** the push decision, as its own change, with its own backup.

## Options

| | A. Stay local, never push (status quo) | B. Push v74 to the fork now | C. Push later, after prerequisites |
|---|---|---|---|
| Matches config | yes (`no-push: true`, pull-only) | needs a deliberate override | needs a deliberate override |
| Risk to others | none | unknown clones break on fetch | contained by checks first |
| Rollback | local: restore the backup | needs the saved v66 ref and force-push | same as B, rehearsed |
| Fork copy | stays v66, goes stale | current | current |
| Cost | none; fork copy decays | low, but unmodelled | small, bounded |
| Fits "not sure we've modeled contrib mode" | yes | no | yes |

What the fork's Dolt copy is *for* is the open modeling question. For a pull-only hive it is at
most an off-host copy of the factory's store; the git `origin` role of the fork (code PRs) does
not need it. If the operator wants an off-host backup, a bh-managed backup of the verified store
serves that without publishing a schema upstream-adjacent clones may choke on.

## Recommendation

**Option A now, Option C only on a named need.**

1. Keep the hive local-only at v74, `no-push: true` unchanged. The hive is a pull-only
   contribution target; nothing depends on the fork's Dolt ref.
2. Do not run `bh hive migrate-storage` on it until a bd-1.4 mechanism exists (`bh-h4a82k.7`
   follow-up). Track that separately.
3. Push only if the operator names a need (off-host copy, a second machine, a collaborator), and
   then only through the runbook below, after the "who clones it" checks pass.
4. Model contrib mode explicitly before any push: write down what the fork's `refs/dolt/data` is
   for. That is a follow-up (proposed `chore(beads): model the contrib hive's fork ref`), not this
   bead.

## Push runbook (operator action; not run, not rehearsed)

Preconditions: nobody else fetches the fork's `refs/dolt/data` (checks above); bd 1.4.x on `PATH`;
the factory holds the writer slot for this hive; no agent session is writing it. Disk floor of
10 GB free on `/data` and `/`.

1. **Freeze the local store.** Stop agents touching the hive, then take and verify a fresh cold
   copy: `cp -a /data/bees/beadhive/repos/contrib/briancripe/beads/.beads
   ~/.beadhive/backups/bd140-prepush-<UTC>` and confirm the issue count matches
   (`bh bd -r bd count`, expect 2374 or the current value). The existing
   `bd140-premigrate-bd-20261219T220108Z` is the pre-migration state, not the pre-push state.
2. **Save the fork's v66 ref (the rollback anchor).** In the repo checkout:
   `git ls-remote origin refs/dolt/data` and record the sha. Fetch it into a local backup ref so
   the objects survive: `git fetch origin refs/dolt/data:refs/backup/dolt-data-v66-<UTC>`. If the
   fetch fails, **stop**: without it a rollback is impossible.
3. **Check descent.** The local Dolt history must descend from the fork's recorded commit
   (a fast-forward). If bd reports divergence, stop and re-decide; do not force.
4. **Override the guard once, explicitly.** `no-push: true` blocks the push on purpose. Run the
   push with the override scoped to one command (for example `bd dolt push` from the checkout with
   the config key unset for that run), never by committing a config change. Confirm the exact
   spelling with `bd dolt push --help` on the installed bd first (**unverified**; bd 1.4 flag
   names were not exercised here).
5. **Push.** `bd dolt push`, then verify: `git ls-remote origin refs/dolt/data` shows a new sha,
   and a throwaway clone read with bd 1.4.0 (in a scratch directory, never the live store) reports
   v74 and the same issue count.
6. **Restore the guard.** Confirm `.beads/config.yaml` still has `no-push: true` and
   `dolt.auto-push: false`, and that `bh sync` still treats the hive as pull-only.

## Rollback

| When | Action |
|---|---|
| Before step 5 (nothing pushed) | Nothing to undo. If the local store was disturbed, restore the step-1 copy over `.beads`. |
| After the push, nobody else has fetched | `git push --force origin refs/backup/dolt-data-v66-<UTC>:refs/dolt/data` (restores the recorded v66 sha), then `git ls-remote origin refs/dolt/data` equals the step-2 sha. The local store stays v74. |
| After the push, another clone fetched | Not recoverable from the fork alone: restore every such clone from its own backup, then force-push as above. This is why the checks come first. |
| Local store damaged | Restore `bd140-prepush-<UTC>` (or, for a full undo of the 1.4 migration, `bd140-premigrate-bd-20261219T220108Z` with bd 1.3.4). The v74 to v66 move is not supported by any binary. |

Rollback never uses `bd compact` or `bd flatten` (repo policy: bead history is an archive).

## Follow-ups (not done here)

- `chore(beads)`: write the contrib-mode model (what the fork's Dolt ref is for, who may fetch it).
- `bh hive migrate-storage` on bd 1.4.x for embedded hives, once `bh-h4a82k.7`'s refusal is
  replaced by a mechanism; this hive is its first user.
- Verify the "who else clones" unknowns against GitHub (operator).
