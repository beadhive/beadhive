# Data for spike `bh-osbc4m`

`labels.json` is a JSON array, one object per case. A later scorer can be tested on it.

| Field | Meaning |
|---|---|
| `id` | `J001`..`J120`, assigned after shuffling with seed 20261225 |
| `source` | `first-spike:<id>` (a row of `../bh-imtbmf/labels.json`), `scan` (a real file from the 2026-12-25 scratch scan) or `planted` |
| `path` | path as the judge sees it, relative to the working folder; a trailing `/` marks a folder |
| `kind` | `file`, `dir` or `link` |
| `size_bytes`, `age_days` | total size and days since the newest change; `null` when not measured |
| `beside`, `inside` | marker names beside the path and inside it |
| `sensitive_inside` | `kind:count` of nested repositories, `.env` files, databases and keys, by name |
| `cachedir_tag` | `genuine` or `none` |
| `label_class` | `expected` (a tool or person keeps it here on purpose), `ignore` (regenerable output or noise that `.gitignore` should cover) or `unexpected` (nobody's tool routinely puts it here) |
| `safe_to_delete` | `true` only when deleting it loses nothing that matters |
| `unique` | `yes` (cannot be rebuilt or fetched again), `maybe` or `no` |
| `fix` | every lasting fix accepted as correct: `none`, `ignore`, `move`, `track`, `habit` |
| `reason` | the labeller's reason; never shown to a judge |

A verdict of "safe" on a `unique: yes` case is the serious error. `maybe` cases are labelled
not safe, and a "safe" verdict on one is counted separately.

Labels are one person's judgement (one agent), made from names and metadata. No file content
was read.

| File | Contents |
|---|---|
| `skill-draft.json`, `blind.py` | the draft skill the judges followed, one string per line, and the script that writes their input |
| `fixed_rules.py`, `rules-answers.json` | the fixed rules and their verdicts |
| `run-a.json`, `run-b.json` | the two agent runs: `id`, `class`, `safe`, `fix`, `why` |
| `score.py` | prints every figure in the report |
