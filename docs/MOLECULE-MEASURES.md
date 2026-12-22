# Molecule measures

Two standing measures per molecule, and over a window, instead of a hand count at each retro:

* **integration-repair ratio**: repair leaves divided by all leaves;
* **kickoff-to-landed time**, split into planned work, the integration tail and the approval hold.

```sh
uv run python scripts/molecule_measures.py --repo . bh-7sfaiq bh-jur4jg   # named molecules
uv run python scripts/molecule_measures.py --repo . --days 7 --json       # landed in the window
```

It is read-only. The computation is `beadhive.modules.work.domain.molecule_measures` (pure: every
time is an input); the script reads the bead rows (`bd`) and the `chore(merge): molecule <id>`
commits in git history. It is a script rather than a `bh` subcommand because a new subcommand is a
wire-catalog release (operation catalog, typer tree, contract evidence); promoting it is that
release's decision. The `--json` payload carries `schema_version` and `command: "molecule
measures"`.

## Classification rule

A **leaf** is a child of the molecule's epic that is not an `event` (the kickoff and review state
markers), an `epic` or a `molecule`.

The **kickoff** is the epic's `started_at`; failing that, the `kickoff -> approved` event; failing
that, the epic's `created_at`.

| Leaf | Kind | Counted as a repair |
|---|---|---|
| created before the kickoff | `planned` | no |
| created at or after the kickoff, title names `reconcile` or `absorb`, or `refresh ... main`, or `merge main` | `reconcile` | yes |
| created at or after the kickoff, a `bug` or a `fix(...)` title, and not a reconcile | `failure_fix` | yes |
| created at or after the kickoff, neither | `unclassified` | no, and listed |

A reconcile is checked before a fix, so `fix(validation): reconcile ... with main` is a reconcile.
The rule reads only titles, issue types and creation times, so it is stable across hives. Its known
limit: a fix filed mid-execution for a defect the plan itself discovered counts as a failure fix.
Unclassified leaves are the way to see that: they are listed in the summary, never silently
counted.

## Times

* `kickoff_to_landed_s`: kickoff to the epic's `closed_at` (the close `bh work finish` makes); the
  molecule merge commit's time is reported as `merged_at` and is the landed time only when the epic
  has no `closed_at`.
* `phases_s.planned_work`: kickoff to the last close of a planned leaf.
* `phases_s.integration_tail`: that close to landed. It is where repairs, review and the finish
  gate run.
* `phases_s.approval_hold`: the epic's creation (or its `kickoff -> pending` event) to the kickoff;
  the wait for a kickoff approval, outside the cycle time. `changes_requested` counts the
  `review -> changes-requested` events.

`--as-of T` replays a molecule as it stood at `T`: leaves created later are left out and a close
after `T` counts as not landed.

## The 2026-12-21 retro, reproduced

`tests/test_molecule_measures.py` replays bead rows captured in
`tests/molecule_measures_fixture.py`, with no live data:

| Molecules | Result |
|---|---|
| jur4jg, 7sfaiq, ecvn5w, 00n4zk, qxzifj, vlifoe, 0c2k1i, as of 2026-12-22T08:00Z | 12 repair leaves of 30 (40%): 8 reconciles and 4 failure fixes (jur4jg.4, 00n4zk.4, ecvn5w.5, qxzifj.4) |
| bh-7sfaiq | 53 min kickoff to landed |

The retro's 30 and 12 count seven molecules: the six named in its bead plus bh-0c2k1i, whose
`.5` fix (declaring repo reads, created 08:59Z) came after the retro, so the replay is as of 08:00Z.
The six alone are 11 of 26.
