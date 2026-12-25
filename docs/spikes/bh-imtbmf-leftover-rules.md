# Spike `bh-imtbmf` — can open source rule data tell leftovers from unique files?

**Bead:** `bh-imtbmf` · **Seat:** `dev/hazel-ep` · **Type:** research-only (no product code)
**Feeds decision on:** `bh-mw05l6` (build leftover detection natively, narrow it, or stop)

## Question

1. Which rule sources recognise rebuildable leftovers **without ever calling a unique file
   disposable**?
2. Can combined `.gitignore` templates cover a repo's leftovers without hiding files it tracks?

This does not ask whether deletion should be automatic, or how to judge files no rule knows
(`bh-osbc4m`).

## Method

1. **Labels first.** 129 paths were labelled by hand as `disposable`, `keep` or `unsure` and
   committed before any rule ran (commit subject "hand label leftover paths before running any
   rule", where the file is `labels.tsv`; it was later converted to JSON). The labels are in
   commit `b3fd9b05d`. It was rewritten later to replace one private name (the path of `L055`,
   now `.app-marker`); no other label or answer changed, and the author date is the original.
   They come from 15 hives on one host, the 12 paths in GitHub issue 94 and planted hard cases.
   Two planted cases, `L130` and `L131`, were added **after** the first scoring run to attack
   the guards; their reason text says so.
2. **Names only.** Real worktrees and clones were read with `git status --ignored` and directory
   listings. No content of an untracked or ignored file was read except the first 43 bytes of
   `CACHEDIR.TAG`; tracked `.gitignore` files were read for the comparison in section 7. Nothing
   there was changed.
3. **Rules as data.** `gen_rules.py` turns each pinned source into rows of `rules.json`
   (folder name, markers required beside it, names required inside it). No source code was run.
   The transcription of kondo joins its marker and folder constants by hand-written table.
4. **Scoring.** `python3 docs/spikes/bh-imtbmf/evaluate.py` scores every source and guard from
   `labels.json`, `context.json` (the facts each rule asks about each path) and `rules.json`.
5. **Deletion trial** on a throwaway copy of the planted repositories (`hard.py`).
6. **Sweep** of all 1,427 untracked or ignored records on the host, names only.

`context.json` was collected by a script that is not committed, because it maps the anonymous
hive codes to real repositories. So the scores can be re-run from this tree, but the collection
of facts from real hives cannot.

Some figures have **no committed script** and cannot be re-run from this tree: the deletion
trial totals (`hard.py` plants the cases, but the script that deleted is not here), the sweep of
1,427 records, the `.gitignore` table in section 7 and the count of 83 tracked names matching
claudekit's patterns.

Guards tested on top of the rules:

| Guard | A claimed folder is kept when |
|---|---|
| `any` | it holds `.git`, `.env*`, a database, a key or a state file, at any depth |
| `hazard` | the same, but key files inside an installed package do not count |
| `ignored` | git does not ignore it (so `?? build/` is never claimed) |
| every guard | it is a symlink |

## Evidence

### 1. The labelled set

131 paths: 53 `disposable`, 42 `keep`, 36 `unsure`. Stacks: Python, Rust, Node/TypeScript,
OpenTofu, Go, BAML, static site. Hives are `H1` (this repository) to `H15`; `I94` is the issue
report, whose marker files are **assumed** because the reporter's disk cannot be seen; `HC` is
planted. `unsure` counts separately: a claim on it is neither correct nor proven wrong.

### 2. Each source, and what it added

"Missed" is out of 53 disposable paths. "Wrong" is a claim on a `keep` path.

| Source alone | correct | missed | wrong | unsure |
|---|---|---|---|---|
| npkill | 19 | 34 | 5 | 0 |
| asimov | 11 | 42 | 5 | 0 |
| projclean | 6 | 47 | 4 | 0 |
| kondo | 10 | 43 | 3 | 0 |
| `CACHEDIR.TAG` | 10 | 43 | 2 | 0 |
| claudekit patterns | 1 | 52 | 0 | 0 |
| today's `bh` junk globs | 21 | 32 | 10 | 4 |

| Added in order | correct | wrong | new correct | new wrong | Keep? |
|---|---|---|---|---|---|
| npkill | 19 | 5 | 19 | 5 | yes, the base |
| + asimov | 19 | 6 | 0 | 1 | no |
| + projclean | 19 | 6 | 0 | 0 | no |
| + kondo | 19 | 6 | 0 | 0 | no |
| + `CACHEDIR.TAG` | 20 | 7 | 1 | 1 | yes, although it adds a wrong claim (see below) |
| + claudekit | 21 | 7 | 1 | 0 | no, see below |

- claudekit's one gain is `test-results/`, matched by its `test-*` pattern. The same patterns
  match **83 tracked file or folder names** in the hives on this host (`test-*.sh` 34,
  `test-*` 29 and others), so they are not safe even as hints for deletion.
- `CACHEDIR.TAG` is kept **although it adds a wrong claim** (`L127`) with no guard. With the
  `hazard` guard it adds one correct claim (`L128`) and no wrong one. With `hazard` and
  `ignored` together it changes nothing on this set: npkill alone also scores 16 / 37 / 1 / 0.
- asimov adds `build` next to `setup.py`, which is where `L130` fails. It is written to skip
  folders in backups, not to delete them.

### 3. Guards

| Set and guard | correct | missed | wrong | unsure |
|---|---|---|---|---|
| all six, no guard | 21 | 32 | 7 | 0 |
| all six, `any` | 18 | 35 | 3 | 0 |
| all six, `hazard` | 19 | 34 | 3 | 0 |
| all six, `hazard` + `ignored` | 17 | 36 | 2 | 0 |
| **npkill + `CACHEDIR.TAG`, `hazard` + `ignored`** | **16** | **37** | **1** | **0** |
| npkill + `CACHEDIR.TAG`, `hazard` only | 18 | 35 | 2 | 0 |
| self-identifying folders only, `hazard` | 10 | 43 | 1 | 0 |
| kondo alone, `hazard` + `ignored` | 9 | 44 | **0** | 0 |
| kondo + claudekit, `hazard` + `ignored` | 10 | 43 | **0** | 0 |
| claudekit alone, any guard or none | 1 | 52 | **0** | 0 |
| today's `bh` junk globs, no guard | 21 | 32 | 10 | 4 |

"Self-identifying" means a genuine `CACHEDIR.TAG`, a virtualenv with `pyvenv.cfg`, or a
`__pycache__` holding only `.pyc` files.

- The `any` guard holds every real virtualenv that ships a certificate bundle (`*.pem`).
  Ignoring key names inside installed packages recovers those, and would also miss a unique key
  saved inside a package folder.
- The `hazard` guard holds `mypy` caches, because they are SQLite databases.
- Results by origin for the recommended set with both guards:

| Origin | disposable claimed | keep claimed | unsure claimed |
|---|---|---|---|
| observed on this host | 15 / 46 | 0 / 24 | 0 / 31 |
| assumed (issue 94) | 1 / 5 | 0 / 2 | 0 / 5 |
| planted | 0 / 2 | 1 / 16 | — |

On the real paths observed on this host, all six sources made **0 wrong claims even with no
guard**. So "0 of 55" `keep` or `unsure` paths claimed says nothing about whether the guards
work; only the planted cases test them.

### 4. Every wrong "disposable"

| Id | Path | Who claims it | Cause | Which guard stops it |
|---|---|---|---|---|
| `L114` | new source in untracked `build/` beside `setup.py` and `build.gradle` | npkill, asimov, projclean, kondo, `bh` | the folder name and marker are all the rule looks at | `ignored` |
| `L117` | untracked file in a committed `dist/` | `bh` | glob `dist/**` | none of these; `bh worktree prune` keeps the tree as `DIRTY` |
| `L118` | `.env` and key in `__pycache__/` | npkill, `bh` | the whole folder is claimed | `hazard` |
| `L119` | `.env` and key in `node_modules/` | npkill, asimov, projclean, kondo, `bh` | the whole folder is claimed | `hazard` |
| `L120` | database inside `target/` | npkill, asimov, projclean, kondo | the whole folder is claimed | `hazard` |
| `L124`, `L125` | symlinks named `node_modules`, `dist` | `bh` | glob matches the link name | link check |
| `L126` | nested git repository in `dist/` | `bh` | glob `dist/**` | `hazard` |
| `L127` | key in a genuinely tagged cache folder | `CACHEDIR.TAG` | the tag speaks for the tool, not for the files | `hazard` |
| `L130` | new source in an **ignored** `build/` | asimov, `bh` | folder name and marker | **none of these guards** |
| `L131` | hand-written note in a real virtualenv | npkill, asimov, projclean, `CACHEDIR.TAG`, `bh` | the whole folder is claimed | **none** |
| `L008` (real) | `dist/` here: hand-run proof logs and a proof checkout | `bh` | glob `dist/**` | `hazard` (it holds `.git`) |

`bh`'s globs also claimed four `unsure` paths: two `.beads/backup/` folders (`L030`, `L050`) and
two `dist/` folders (`L070`, `L075`).

**The `bh` rows score what the junk globs call junk, not what `bh` deletes.**

- `L117` is in a tree with uncommitted changes, which prune keeps as `DIRTY`.
- The trial deleted everything the globs claim from a throwaway copy: 13 planted files. It did
  not run `bh worktree prune`. 9 of the 13 are in trees that prune keeps as `DIRTY`, including
  both `.env` files, both keys, the nested repository and the tracked edit. Only the four
  `proj-i` files are ignored by git.
- `L008` is in the main clone, which prune never removes.

**`bh` can still lose ignored files today**, and changing the globs alone does not fix it:

1. The globs skip `dist/` and similar folders without looking inside (`scan_precious`,
   `src/beadhive/precious.py`).
2. git reports an ignored folder as one entry, and the scan matches names against that entry.
   A small `.env` inside an ignored folder is missed when the folder is under the size
   threshold (`precious_min_bytes`, 1 MiB by default) and its own name matches no precious
   glob.
3. `impl_reclaim_merged` (`src/beadhive/worktree_cleanup.py`) never calls `scan_precious`, so a
   merge with `worktrees.reclaim_on_merge` (on by default) deletes even an ignored `.env` at
   the root of the worktree.

No command names the files lost this way.

### 5. Hard cases in the design

| Case | Result |
|---|---|
| source folder named `build/` | **claimed** by four sources and `bh`; kept only by `ignored` (`L114`), and not at all once ignored (`L130`) |
| source folders named `lib/`, `var/` | claimed by nobody (`L115`, `L116`) |
| committed `dist/` | no source has a Node or Python `dist` rule beyond asimov's `setup.py` one; `git status` lists only the changed files, so a candidate list built from it never offers the whole folder. `bh`'s glob still matches the files (`L117`), though prune keeps that tree as `DIRTY` |
| `.env` and key files inside a cache folder | claimed without a guard, held by `hazard` (`L118`, `L119`, `L127`) |
| database next to build output | not claimed by anyone (`L121`); a database *inside* it is held only by `hazard` (`L120`) |
| nested project | its `node_modules/` is correctly claimed (`L122`); a `target/` with no marker is not (`L123`) |
| symlink out of the worktree | no source claims it; `bh`'s globs do (prune keeps that tree as `DIRTY`). Removing the link left the outside files intact (`L124`, `L125`) |

Trial totals on the planted copy: all six without a guard removed 16 files; all six with
`hazard` + `ignored` removed 4 (the `L130` and `L131` folders); self-identifying with `hazard`
removed 5, of which one (`my-notes.md`) is unique and one folder is a correct claim.

### 6. Recall

The recommended set finds 16 of 53 disposable paths. It misses, among others: every `dist/` in
Node and Python projects (no rule in npkill), `.coverage` and coverage reports, `.hypothesis/`,
framework files such as `next-env.d.ts` and `*.tsbuildinfo`, `.astro/`, `*.egg-info/`, folders
left holding only bytecode under another name, and all of `bd`'s runtime files
(`dolt-server.port`, `last-touched`, lock files). On issue 94's paths it finds only
`.terraform/` (with an assumed lock file) out of 5 labelled disposable.

The sweep shows why recall by count looks much better than recall by kind: of 1,427 records,
all six sources claim 993, of which 882 are `__pycache__/`. The claimed names are only
`__pycache__`, `.venv`, `node_modules`, `.ruff_cache`, `.pytest_cache`, `.mypy_cache`, `.next`,
`.turbo`, `.terraform` and `target`. The hazard guard holds two (the `mypy` caches).

### 7. Combined `.gitignore` suggestions

Templates were chosen from tracked marker files. "Covers" is how many of the repo's currently
ignored leftovers the templates alone would ignore. "Dropped" removes every entry that hides a
tracked file (repeated until none is hidden) and every generic unanchored folder name.

| Repo | Templates | Entries absent from the root `.gitignore` | Newly covered leftovers | Covers, before → after drops | Tracked files hidden before drops |
|---|---|---|---|---|---|
| H1 | Python, Rust | 80 | 0 | 130 → 128 of 157 | 4 (`*.log`) |
| H2 | Node, Nextjs | 69 | 0 | 55 → 43 of 76 | 0 |
| H5 | Python, Terraform | 82 | 0 | 1 → 1 of 16 | 2 (`lib/`) |
| H7 | Python | 82 | 0 | 5 → 4 of 23 | 0 |
| H9 | none (no marker) | 0 | 0 | 0 → 0 of 17 | 0 |
| H11 | Python, Node, Nextjs, Rust, Go | 133 | 0 | 3 → 2 of 4 | 119 (`lib/` 92, `coverage` 27) |

- Entries dropped as too broad: `build/`, `dist/`, `lib/`, `lib64/`, `var/`, `env/`,
  `target/`, `out`, `logs`, `coverage`, `downloads/`, `eggs/`, `parts/`, `sdist/`, `wheels/`,
  `cover/`, `instance/`, `pids`, plus `*.log` and `*.lcov` where they hid tracked files.
- Dropping them costs real coverage (H2 loses 12, mostly `dist/`). Those entries belong in the
  suggestion **anchored next to their marker**, for example `/packages/x/dist/`, not bare.
- "Newly covered" is 0 everywhere because these hives are already well ignored; only H9 has
  unignored leftovers (agent skill folders), and no template covers them. So this sample shows
  the harm templates can do, and does not show a benefit for an existing, maintained repo.
  A repo with no `.gitignore` was not measured.
- No template used covers agent and tracker files: `.beads/*` runtime files, `.bh/`,
  `.repowise/`, `.vscode/`, `.mcp.json`. `Global/Agents.gitignore` lists some agent tools but
  none of these; it was read, not scored.

### 8. Sources, commits and licences

| Source | Commit | Licence | Used for | Attribution if copied |
|---|---|---|---|---|
| voidcosmos/npkill | `ca908483869c51ccf81dcde05a717c165b053785` | MIT | rules | copyright line and licence text |
| AsimovMac/asimov | `76211dacc72a15e614981f58081f81a8fca65f4b` | MIT | rules | same |
| sigoden/projclean | `635832bd867c66774a4843770b8887693bc1bc84` | MIT or Apache-2.0 | rules | same (take MIT) |
| tbillington/kondo | `1d351ca80b3d3adfad9bbe7db872c27359190210` | MIT | rules | same |
| carlrannaberg/claudekit | `f22a4f9030520394bf1a517b46ad7585badf5130` | MIT | hints, scored | same; not recommended |
| github/gitignore | `2dd7806f98e9d52e8568c52afe126c0721f38dcf` | CC0-1.0 | templates | none required |
| railwayapp/railpack | `7be2d0d87313fec75b037a1963e809864e0bddc1` | MIT | **not evaluated**; marker files were enough for this test | none unless copied |
| slopgobblercobbler/gitignore-doctor | `a6ee948ef2eb91e0e69964982054d865e80cd8e6` | MIT | **not evaluated**; ideas only | none |
| `CACHEDIR.TAG` convention | specification, not a repository | not checked | signature check | none |

The attribution lines for the copied rule data are in [`bh-imtbmf/NOTICE.md`](bh-imtbmf/NOTICE.md).

## Verdict — **NO-GO**

The recommended set (npkill + `CACHEDIR.TAG`, hazard and ignored guards) claims one unique
file (`L131`), and the acceptance allows GO only when it claims none. It also recognises only
16 of 53 disposable paths.

Some rows did make no wrong claim:

- claudekit alone: 0 wrong, 1 correct. Its one claim is an accidental match, and its patterns
  match 83 tracked names.
- kondo with the hazard and ignored guards: 0 wrong, 9 correct (10 with claudekit added).
  kondo claims `node_modules/` whole and no hand-written note was planted there, nor in an
  ignored `build/` beside a marker kondo reads. It has no virtualenv rule, so `L131` cannot
  touch it. Its zero may be a gap in the cases rather than a property of its rules.

Read this with its limit. On the 129 paths labelled before the first run, the recommended
guarded set made **no** wrong claim. But the guards were chosen after seeing the unguarded
failures, and the case that breaks it (`L131`) was planted afterwards on purpose. It breaks for
a structural reason: a rule that names a folder claims everything in it, and no list of names
can recognise every unique file someone may put there.

For question 2: **no** as raw templates (they hid up to 119 tracked files), **yes** after
dropping entries in this sample (0 hidden), with no measured gain for these already maintained
repos.

## Recommendation

For `bh-mw05l6`, **narrow it**:

1. Do not let any rule set make a worktree `SAFE` or delete without a preview on the strength of
   a folder name alone.
2. If the operator accepts the policy "a folder that a tool generates may be deleted whole,
   including anything hand-placed in it", then build natively from npkill plus `CACHEDIR.TAG`
   only, with all three guards: skip symlinks, require git-ignored for `--yes`, and hold folders
   containing hazard names. On real observed paths it made no wrong claim (0 of 55), but neither
   did the unguarded sources, so only the planted cases speak for the guards. If the operator
   does not accept that policy, only per-file proof is safe, and this spike found no
   source that provides it.
3. Build candidates from `git status`, never from a filesystem walk, so tracked folders are not
   offered whole.
4. For the `.gitignore` advice, drop any entry that hides a tracked file and anchor generic
   folder names beside their marker.
5. Separately from this molecule, fix the three causes in section 4: look inside folders the
   junk globs skip, look inside ignored folders for precious names, and make the
   reclaim-on-merge path run the same scan and name what it removes. Changing the globs alone is
   not enough.

Not checked: macOS; .NET, Java, Ruby, PHP and other stacks absent from this host; contents of any
file; whether each `disposable` label would really rebuild identically; a second labeller.
