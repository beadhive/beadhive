# ADR: Leftover files in finished worktrees — GO, narrowed

**Status:** Accepted by the operator, 2026-12-25.
**Date:** 2026-12-25
**Decision bead:** `bh-mw05l6`, under spike epic `bh-edtjho`. **Request:** `bh-itnf8l`.
**Evidence:**

- [`bh-imtbmf`: can open source rule data tell leftovers from unique files?](../spikes/bh-imtbmf-leftover-rules.md)
  (verdict NO-GO for the rules alone)
- [`bh-osbc4m`: judging the leftover files no rule recognises](../spikes/bh-osbc4m-leftover-judgement.md)
  (verdict GO, for advice only)

This ADR records the decision. It changes no product code. The work is done under the build epic
for `bh-itnf8l`.

## Context

A merged worktree can stay on disk because of files left in it. The operator wants more of them
cleaned up without losing anything one-of-a-kind. Spike epic `bh-edtjho` asked whether fixed rules
can tell rebuildable output from unique files, and what can be said about the rest.

## Decision

**GO, narrowed.** Build a small set of guarded native rules, plus a skill that explains every
other leftover file and asks about each one. The agent advises and never deletes.

The evidence does not support anything wider:

- **Rules.** The recommended guarded set (npkill plus `CACHEDIR.TAG`) recognised **16 of 53**
  disposable paths and missed 37. It made **one wrong claim**, on a planted case: a hand-written
  note inside a virtualenv. No guard stops that, because a rule that names a folder claims
  everything in it. On the files observed on the host it made no wrong claim (0 of 55), but the
  unguarded sources made none there either, so only the planted cases test the guards. The guards
  were chosen after seeing unguarded failures. With both guards, npkill alone scores the same on
  this set; `CACHEDIR.TAG` is kept because it adds one correct claim without the git-ignored guard,
  which `--include-unignored` lifts.
- **Agent.** It explains well: on 93 real files its two runs classed 88 and 84 correctly, against
  59 for fixed rules. It was **not more careful** than fixed rules on real files. Neither made a
  serious error there, and the agent called more doubtful files safe (3 and 6, against 1). Over all
  120 cases, one of the two runs called one unique folder safe. This was one model, two runs, and
  the fixed rules were a weak baseline.

## Rule sources

| Source | Pinned commit | Licence | Use |
|---|---|---|---|
| [voidcosmos/npkill](https://github.com/voidcosmos/npkill) | `ca908483869c51ccf81dcde05a717c165b053785` | MIT | rules for known tool output |
| `CACHEDIR.TAG` convention | a specification, not a repository | not checked | signature check; no data copied |
| [github/gitignore](https://github.com/github/gitignore) | `2dd7806f98e9d52e8568c52afe126c0721f38dcf` | CC0-1.0 | `.gitignore` advice for new hives only |

**Attribution.** Any copy of the npkill data ships the MIT licence text and this line: Copyright
(c) 2025 Estefanía García Gallardo and Juan Torres Gómez. github/gitignore requires none; the
source and pin are still recorded with the data.

**Updating the data.**

1. The data is stored in the repository with its source, pinned commit and licence. Nothing is
   fetched while `bh` runs.
2. An update is an ordinary reviewed change that moves the pin, regenerates the data without
   running upstream code, and shows each rule added or removed.
3. The labelled cases of both spikes run as tests. A change that adds a claim on a unique file is
   refused. The one accepted kind is an ordinary file inside a tool-generated folder.
4. A folder counts only beside its marker file.
5. Rules for stacks the spikes did not test (.NET, Java, Ruby, PHP) stay off until tested. macOS
   was not tested either.
6. Template entries are advice. An entry that would hide a tracked file is dropped, and generic
   folder names are anchored beside their marker.

Another source needs evidence from the labelled cases that it adds correct claims without adding
wrong ones.

## The operator's decisions

| Point | Decision |
|---|---|
| Who acts on a file no rule knows | The skill explains it and asks. The agent never deletes it. |
| Where detection lives | Native, in the `beadhive-worktrees` library, with rules copied in as data. Model scoring is later (`bh-3rpsqp`). |
| Do leftover rules make a worktree `SAFE`? | **Changed. Never by themselves.** The operator sees a preview and confirms with `--yes`. This replaces "a landed worktree with only disposable leftovers becomes `SAFE`". |
| `.gitignore` advice | **Changed. New hives only**, and any entry that would hide a tracked file is dropped. This replaces "existing hives can ask for the same advice". Nothing is written without a yes. |
| What `--yes` may delete | A whole folder that a tool generated, such as `.venv` or `node_modules`. See the accepted risk below. |
| Merged locally | Enough for a worktree to be `SAFE`. Unchanged. |
| Removing a hive's main clone | Needs `main` and every feature branch pushed to the remote. Unchanged. |
| Automatic cleanup | Off by default. When a hive turns it on, it removes only known output that git ignores. Unchanged. |
| Unknown files | No flag deletes them. Unchanged. |

The flags of `bh worktree prune`:

| Flag | Effect |
|---|---|
| `--dry-run` | Previews what would be deleted and the matching rule; changes nothing |
| `--yes` | Deletes known tool output that git ignores |
| `--include-unignored` | Also deletes known output that `.gitignore` does not cover yet |
| `--force` | Both of the two above |

A rule never makes active, unlanded or unreadable work `SAFE`. A worktree with leftovers stays
`HELD` or `DIRTY`, and the output says what `--yes` would remove.

**Accepted risk.** `--yes` may delete an ordinary file that someone placed inside a tool-generated
folder. No rule or list of names can recognise every such file.

## What is always kept

Whatever the flag: unknown files, tracked edits, work that has not landed, links, and folders
holding env files, keys, databases or nested repositories.

One check decides whether a folder holds those env files, keys, databases or repositories:
`bh-a5kqf7` provides it, and the leftover work reuses it without a second copy. `bh-a5kqf7` must
land before the rules, the list command and the prune flags.

That check has limits, as recorded on `bh-a5kqf7` on 2026-12-25:

- It goes by names, and it exempts files inside installed packages and some databases that tools
  generate. A unique file saved inside a package folder is therefore not held.
- Its names do not include state files, such as OpenTofu state. The guard measured in
  `bh-imtbmf` did hold them.

## Related beads

| Bead | What happens |
|---|---|
| `bh-itnf8l` | Replaced by the build epic for `bh-itnf8l`: native, not a plugin, and no rule makes a worktree `SAFE`. |
| `bh-7wtvs` | Folded into the prune flags (`--dry-run`). Its wider asks (a plan fingerprint with `--confirm`, orphan verification checkouts, administrative entries) are not part of this decision. |
| `bh-3czgl` | Folded in as the per-hive setting for automatic cleanup, off by default. Narrower than filed: it removes only known tool output, not every ignored file that is not precious. |
| `bh-shkv1` | Answered by the prune flags, though not as asked. Ignored known output can be deleted with `--yes`. An ignore rule alone never authorises deleting an unknown file, an env file, a key or a database. |
| `bh-aqpxq` | Must land before the onboarding advice, because onboarding can change `.gitignore` while reporting that it did not. The work is tracked on `bh-6tvkj`. |
| `bh-9yrn.3` | Covered in part: the list command shows each leftover's path, size and matching rule, with JSON, for landed worktrees. The `status` marker, `status --precious`, the precious list in `status --json` and worktrees that have not landed stay separate. |
| `bh-3kbh6` | Separate. `bh worktree rm` on a `HELD` worktree still needs its refusal and override. It should use the same check, but this decision does not change `rm`. |
| `bh-c5b0t` | Separate: build directories and compiler caching. |

Also left out of this build: counting repeat leftovers across beads, and advice for existing
hives. Agent scratch folders outside managed worktrees (`bh-qiu6lk`) are not covered.

## Where a later scorer plugs in

One function answers "what is this leftover": the rule and tool, known or unknown, and why it is
held. The list command, prune and automatic cleanup all use it. A later scorer for unknown files
(`bh-3rpsqp`) plugs in there, after the rules and the hold check.

It **can only advise**. It gets path, size, age and tool markers, never contents, and `bh-o2mjz`
applies to the paths. It may add caution or order the questions put to the operator. It never
makes a worktree `SAFE`, never widens what a flag deletes and never applies to what is always
kept. With no scorer, or a failing one, the results are the same.

The skill has the same limit. It asks before anything unrecognised is deleted, never pre-selects,
never deletes in bulk on its own hint, and does not call a folder rebuildable because of its name.

## Alternatives considered

| Alternative | Why not |
|---|---|
| Rules only | They recognise 16 of 53 disposable paths, so most leftovers would stay unexplained. |
| An agent that deletes | One of two runs called a unique folder safe, and the agent was not more careful than fixed rules on real files. |
| More rule sources | Beyond npkill and `CACHEDIR.TAG`: asimov and projclean added no correct claim, kondo none, and asimov added a wrong one. claudekit added one by accident; its patterns match 83 tracked names. kondo alone, guarded, made no wrong claim (9 correct), perhaps only because no case was planted against it. |
| Nothing beyond the P1 fix (`bh-a5kqf7`) | It stops the silent loss but adds no preview, no explanation of what is left and no confirmed way to remove known output. |

The last alternative has real weight. The `bh-a5kqf7` measurement found no `HELD` worktree among
36 to 39 on one host with its rule in place. So the gain from this build is not yet shown. The
build ends with a before-and-after count to settle whether it was worth it.
