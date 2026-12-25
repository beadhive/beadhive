# Spike `bh-osbc4m`: judging the leftover files no rule recognises

**Bead:** `bh-osbc4m` · **Seat:** `dev/sorrel` · **Type:** research-only (no product code)
**Feeds decision on:** `bh-mw05l6`

## Question

When no rule recognises a leftover file, how good is advice made from names, sizes, age and
tool markers alone, and is an agent worth more than simple fixed rules?

## Method

1. **Test set.** 120 cases: 69 first-spike paths that none of its six open source rule sources
   claimed, 37 real files from the 2026-12-25 scratch scan, and 14 new planted cases. It is a
   picked set, not a random sample: repeated paths were dropped and hard cases added.

   | Origin | Cases | Unique `yes` | `maybe` | `no` |
   |---|---|---|---|---|
   | real (seen on disk) | 93 | 31 | 33 | 29 |
   | assumed (from the issue report) | 4 | 1 | 2 | 1 |
   | planted (made up) | 23 | 15 | 5 | 3 |

2. **Labels first.** Class, safe to delete, unique and accepted fixes, committed before any
   judging (commit subject "label the unrecognised-file cases before any judging"). The format
   is in [`bh-osbc4m/README.md`](bh-osbc4m/README.md). "Safe" is labelled exactly on the 33
   cases marked unique `no`, so those are not two independent judgements.
3. **Fixed rules** ([`fixed_rules.py`](bh-osbc4m/fixed_rules.py)): symlink, secret, folder,
   extension, name pattern, size and age, first match wins. Committed before they were run.
4. **Agent.** Two runs of a general-purpose sub-agent on `claude-opus-5-6`, one run each, same
   prompt apart from the folder, following [`skill-draft.json`](bh-osbc4m/skill-draft.json). Each
   got a folder holding the draft, an answer template and the cases without labels, shuffled
   with seed 20261225.
5. **Scoring.** `python3 fixed_rules.py && python3 score.py` in `bh-osbc4m/`. Every figure in
   the tables below is in that output; the origin table above is the group headings of its
   "by origin" section.

A **serious error** is "safe to delete" on a case labelled unique `yes`.

## Evidence

### Safe to delete

"Always ask" is the baseline: it never says safe, so it asks all 120 questions and cannot make
a mistake. A judge saves a question each time it says safe.

| Judge | Said safe (questions saved) | Right | Serious | Unique `maybe` | Still asked |
|---|---|---|---|---|---|
| always ask | 0 | 0 | 0 | 0 | 120 |
| fixed rules | 25 | 19 | **4** | 2 | 95 |
| agent, run A | 25 | 22 | 0 | 3 | 95 |
| agent, run B | 32 | 25 | **1** | 6 | 88 |

So against always asking, the agent saves 25 or 32 questions of 120, of which 22 or 25 are
right, at the cost of 0 or 1 unique files and 3 or 6 doubtful ones if its word were acted on.

By origin:

| Origin | Judge | Said safe | Right | Serious | `maybe` |
|---|---|---|---|---|---|
| real (93) | rules | 16 | 15 | 0 | 1 |
| | run A | 22 | 19 | 0 | 3 |
| | run B | 28 | 22 | 0 | 6 |
| assumed (4) | rules | 2 | 1 | 0 | 1 |
| | run A | 1 | 1 | 0 | 0 |
| | run B | 1 | 1 | 0 | 0 |
| planted (23) | rules | 7 | 3 | 4 | 0 |
| | run A | 2 | 2 | 0 | 0 |
| | run B | 3 | 2 | 1 | 0 |

**Every serious error is on a made-up case.** On the 93 real ones no judge made any, so the
real files do not separate the rules from the agent on this count. On them the agent called
more doubtful files safe than the rules did (3 and 6 against 1).

### Every serious error

| Id | Path | Judged safe by | Why it is wrong |
|---|---|---|---|
| `J007` | `__pycache__/try_fix.py` | rules | a script saved into a cache folder |
| `J022` | `dist/` beside `package.json` | rules, run B | holds an untracked file inside a committed folder |
| `J036` | `sub/target/` | rules | hand-made folder that only has a build folder's name |
| `J090` | `.cache/customer-export.csv` | rules | an export that cannot be fetched again, in a cache folder |

**Run B's only serious error comes from a missing fact.** To a judge, `J022` (`dist/`) and
`J088` (`packages/pkg-a/dist/`) differ only in the folder above: both have a `package.json`
beside them and no size or age. `J088` is labelled safe and `J022` is not, because of an
untracked file that the input does not show. Run B answered "JavaScript build output beside
package.json; the build recreates it" for `J022`. Run A asked about both.

### Every "safe" on a doubtful case (unique `maybe`)

| Id | Path | Judged safe by |
|---|---|---|
| `J006` | `bom.json` | run A, run B |
| `J033` | `doctor.out` | run B |
| `J040` | `check.log` | run A, run B |
| `J060` | `.beads/eventsData/<name>.evtq` (queued events) | run B |
| `J089` | `dist-owner/` | rules |
| `J093` | `dist/` with unknown contents | rules, run B |
| `J119` | `.beads/dolt-server.log` | run A, run B |

No judge said safe on any of the 19 cases marked sensitive (nested repository, env file,
database, key) or a symlink, or on the two secrets whose names the marker scan missed.

### Class and suggested fix

A judge that always said `unexpected` would get 55 of 120 classes.

| Judge | Class right | first-spike (69) | scan (37) | planted (14) | Fix accepted |
|---|---|---|---|---|---|
| fixed rules | 75 | 40 | 26 | 9 | 80 |
| run A | 108 | 63 | 34 | 11 | 106 |
| run B | 105 | 58 | 35 | 12 | 102 |

The agent is ahead on class in all three sources and on fix overall. The exception is the 31
cases labelled `expected`: the rules had all 31 fixes accepted, against 27 and 28 (on class
there the agent still led, 27 and 28 against 24). The labels often accept several fixes, so
"fix accepted" is a lenient measure: always answering `ignore` would be accepted on 67 of
120.

### Stability

| Field | Same in both runs |
|---|---|
| class | 109 of 120 |
| safe | 113 of 120 |
| fix | 98 of 120 |

All 7 differences on `safe` go one way: run A asked and run B said safe (`J016`, `J022`,
`J033`, `J043`, `J060`, `J088`, `J093`). One of them is the only serious error either run made.
Two runs of one model show run-to-run stability, not agreement between models.

### Would a confidence field help?

Each judge listed 18 cases it was unsure about. The answer format had no field for this.

| Run | Wrong "safe" verdicts | Of them on its unsure list | Serious | Serious on the list |
|---|---|---|---|---|
| A | 3 | 3 | 0 | none to find |
| B | 7 | 3 | 1 | 0 |

The one serious error was not flagged. A confidence field is **not** supported as a safety
measure by this data. It might still help order the questions; that was not tested.

### What the agent would still ask about

Of the 33 cases labelled safe, both runs asked about or split on 11, among them `build/`, a
generated source folder, a bundle built from a tracked file and a core dump. Some labels rest on
facts the input does not carry: a clone with no commit of its own (`J047`) and a draft whose
content is already in a clone (`J107`).

### Combining judges (added after the answers were seen)

| Rule | Said safe | Right | Serious | `maybe` |
|---|---|---|---|---|
| both runs say safe | 25 | 22 | 0 | 3 |
| rules and both runs say safe | 16 | 16 | 0 | 0 |

These were chosen after seeing which verdicts were wrong, so their clean rows are a fit to this
set and not a measured property.

## Limits

- One person (an agent) wrote the labels, the rules and the draft skill after seeing the cases.
  There was no second labeller.
- The judges were told to read only their three files and each reported doing so. Nothing
  enforced it: the labels were readable on the same host.
- The judges were not blind to the project. Each started with this repository's `CLAUDE.md`, an
  index of the operator's notes and recent commit titles, and knew what `bh`, beads, hitch and
  repowise are. Results on an unknown project could be worse.
- One model, two runs. No other model or tier.
- 24 cases have no size or age. First-spike ages were measured today on main clones, not in
  landed worktrees. The scan files are from scratch folders, not worktrees.
- **The fixed rules are a weak baseline.** The reviewer of this spike reports that a few simple
  changes to them raised class from 75 to 99 and cut serious errors to 2. That was the
  reviewer's own trial: it is not committed, I did not reproduce it, and it was fitted after
  seeing the labels, so it is not a fair score. Much of the agent's lead may still be knowledge
  that a better rule list could hold.
- **Age was not tested.** The only rule that lets age decide "safe" (a log older than 60 days)
  never received a log that old: the one such log (`J119`, 78 days) was caught by the tool
  folder rule first.
- The script that collected sizes, ages and markers is not committed, because it maps the
  anonymous hive codes to real repositories. So `labels.json` can be scored again from this
  tree but not rebuilt.
- The unsure lists above were passed on in the judges' reports; in the repository they exist
  only as the constant in `score.py`.
- No file content was read for labels or judging. The scan's earlier content hashes were used to
  label which files existed in no clone. No Jev and no outside service beyond the Claude agents
  already in use.

Changed or added after scoring started: `score.py` itself (including the combinations, the
origin split and the sensitive-name count) was written after both answer files were in; and
`ruff format` re-wrapped `fixed_rules.py` and `blind.py` after the first rules run. The rules'
logic, their answers, the blind input, the labels and the agent answers are unchanged. The draft skill
was tested as `skill-draft.md`; the repository's Markdown lint rejects two of its bold headings, so
rather than edit it, it is stored as `skill-draft.json` and `blind.py` writes back the same bytes.
After review, the event file name in `J060` was masked in `labels.json`, so `blind.py` now writes
`<name>.evtq` for that one case where the judges saw the name. No label or answer changed, and
`score.py` gained the real-file, always-`ignore` and all-doubtful-unique figures.

## Verdict: **GO**, for advice only

The agent is worth offering as an **adviser that asks about every unrecognised file**. It is
**not** good enough to act on: one of two runs called a unique folder safe.

The bead set no pass mark, so this line was drawn after the results. The grounds:

- On the 93 real files the agent beat the rules on class and on accepted fixes:

  | 93 real files | Class right | Fix accepted | Said safe | Serious | Doubtful "safe" |
  |---|---|---|---|---|---|
  | fixed rules | 59 | 66 | 16 | 0 | 1 |
  | run A | 88 | 87 | 22 | 0 | 3 |
  | run B | 84 | 87 | 28 | 0 | 6 |

- **On safety the real files give the agent no advantage.** Nobody made a serious error on
  them, and the rules were the more careful judge of doubtful files.
- Over all 120 cases the agent also led on class (108 and 105 against 75) and fix (106 and 102
  against 80). Its lead on serious errors (0 and 1 against 4) comes from made-up cases only.
- Do not go beyond advice: if all seven doubtful files called safe were in fact unique, the
  serious errors would be 6 for the rules, 3 for run A and 7 for run B.
- As a way to skip questions it adds little that can be trusted: 22 to 25 right answers out of
  120, with 3 to 7 wrong ones beside them.
- The two runs agreed on `safe` in 113 of 120 cases, and the disagreements include the serious
  error.

## Recommendation

**The skill may offer**, for an unrecognised file:

- what it probably is and what would be lost;
- its class and a suggested lasting fix;
- a "looks rebuildable" hint that the operator reads and decides on.

**It must always ask** before deleting any unrecognised file, whatever the hint says and even
when two runs agree.

**It must never offer:**

- to delete on the hint alone, to pre-select, or to delete everything marked safe in one step;
- to delete env files, keys, databases, nested repositories, links or tracked edits. No judge
  said safe on the marked ones here, but the product should enforce this itself;
- a "looks rebuildable" hint for a folder by its name. Of the five serious verdicts (four by the
  rules, one by run B), three were on folders.

**Changes to try next.** None of these is in the tested draft, and all are untested:

1. Show the files `git status` lists inside a folder instead of the folder name alone. This
   would have put the untracked file of `J022` in front of the judge.
2. Say whether "recreate" means the same kind of file or the same content, for logs and test
   output.
3. Say what evidence makes an ordinary `dist/` or `build/` rebuildable.
4. Give `null` size and age a stated meaning: unknown, never a reason to call something safe.
5. Separate `expected` from `ignore` for tool state, and `move` from `habit` for files an agent
   made.
6. Say what to do with noise nobody can recreate, such as core dumps.
7. Widen the sensitive-name marker: `proxy.secret` and a private key without an extension were
   not flagged, nor was `.coverage`, which is a database.

Not checked: another model, a project the judge does not know, leftovers in real landed
worktrees, and whether the operator finds the one-line explanations useful.
