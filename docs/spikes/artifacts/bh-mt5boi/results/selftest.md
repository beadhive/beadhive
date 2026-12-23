# Spike bh-mt5boi: selftests

Generated 2026-12-22T14:17Z by running each script's `selftest` with `python3 -I` from the repo
root.
No vendor binary, model or network is involved.

## `adr_to_actual_rules.py selftest`: 12 cases

```text
ok   per-policy renders one document per entry
ok   rule line keeps the id and level
ok   scope globs carried
ok   source path points at docs/design
ok   change types noted, not scoped
ok   judgment filter drops the repo-policy test
ok   per-adr unions the scopes
ok   per-adr keeps both rules
ok   census counts
ok   census prose keywords, uppercase only
ok   census prose words, any case
ok   census kinds
0 failures
```

## `convention_port.py selftest`: 67 cases

```text
ok   43 rules from the 5 policy ADRs
ok   15 deterministic, 18 attest, 10 reminders
ok   a config change (contracts.py, CONFIGURATION.md) selects CFG-1 and CFG-7
ok   CFG-1 answered from the ledger, red
ok   CFG-7 left to the reviewer
ok   registry verdicts are not advisory
ok   report status is conflicting
ok   a new top-level test selects INV-1 (git-glob tests/**/*.py)
ok   a deletion selects INT-6, an add does not
ok   brief ignores change type
ok   change digest is stable
ok   a ledger verdict at another tree does not answer this one
ok   digest is length-prefixed: a NUL inside a field does not collide
ok   digest tells an absent head tree from an empty one
ok   a plan with no declared paths is not_checked for every rule, never not_applicable
ok   adapter maps conflicting and followed
ok   adapter drops rules the registry does not define
ok   adapter verdicts are advisory
ok   exit 6 becomes not_checked for every selected rule
ok   adapter report covers exactly the built-in selection
ok   selected rules the adapter did not judge are not_checked, and noted
ok   a registry rule outside the selection is dropped, and noted
ok   judging 1 of the selected rules is not met overall
ok   exit 1 with unparseable output is not_checked for every selected rule, never green
ok   exit 0 with empty output is not_checked for every selected rule, never green
ok   exit 1 with no verdicts is not_checked for every selected rule, never green
ok   exit 0 with a non-object JSON is not_checked for every selected rule, never green
ok   a rule judged twice keeps its most severe outcome
ok   version-gate refusal (78) is not_checked, never green
ok   a clean exit 0 run judging every selected rule followed is met (the adapter can be green)
ok   adapter, plan with no declared paths, exit 6, empty output: not_checked on every rule, answerer plan
ok   adapter, plan with no declared paths, exit 0, {}: not_checked on every rule, answerer plan
ok   the vendor's left-out note after the JSON makes every selected rule not_checked, note kept
ok   exit 1, status conflicting, every selected rule followed, no conflict anywhere: incoherent, not_checked
ok   exit 1, status conforming, every selected rule followed, no conflict anywhere: incoherent, not_checked
ok   exit 0, status conflicting, every selected rule followed, no conflict anywhere: incoherent, not_checked
ok   status 'error' with every rule followed is not_checked
ok   status 'not_checked' with every rule followed is not_checked
ok   status missing or null with every rule followed is not_checked
ok   status a list with every rule followed is not_checked
ok   a verdict that is a list is not_checked and noted, no crash
ok   a verdict that is an object is not_checked and noted, no crash
ok   a verdict that is null is not_checked and noted, no crash
ok   JSON nested 100000 deep (array) is not_checked, no crash
ok   JSON nested 100000 deep (object) is not_checked, no crash
ok   an unknown verdict string (FOLLOWED) is not_checked, and noted per rule
ok   exit 1 whose only conflict is outside the selection: not_checked on every selected rule, the drop noted
ok   exit 1 whose only conflict is on an unknown id: not_checked on every selected rule, noted
ok   exit 1 whose only conflict is on a lowercase id: not_checked on every selected rule, noted
ok   exit 1 whose only conflict is on an id with a trailing space: not_checked on every selected rule, noted
ok   exit 1 whose only conflict is on an id with a zero-width space: not_checked on every selected rule, noted
ok   exit 1 with a conflict inside and one outside the selection: conflicting, the drop noted
ok   output one byte over budget.max_input_bytes is not_checked on every selected rule
ok   output over the default 2,000,000 bytes is not_checked, even when it is clean JSON
ok   evidence and reason are cut to NOTE_CHARS, and the pre-pass carries the cut evidence
ok   20,000 duplicate entries collapse into one note with its count
ok   5,000 dropped ids are listed as 10 and a count
ok   an unknown top-level key (partial) is not_checked on every selected rule, noted
ok   an unknown top-level key (truncated) is not_checked on every selected rule, noted
ok   an unknown top-level key (skipped_files) is not_checked on every selected rule, noted
ok   a lone surrogate in a reason or span is replaced, and the report encodes as UTF-8
ok   a failure inside the mapping is not_checked on every selected rule, never a crash
ok   an empty selection (a diff with no paths) is not_applicable as the built-in says, the vendor not consulted
ok   sweep: 11 exit codes x 48 output shapes x 3 changes = 1584 runs, none raises, every report's text bounded and UTF-8, green only for a clean conforming exit 0 run on a change with paths (10 green)
ok   pre-pass annotates the conflict and the advisory met
ok   pre-pass adds nothing for a deterministic met
ok   plan argv uses plan-check
0 failures
```

## `eval_actual.py selftest`: 19 cases

```text
ok   24 bead merges parsed from bh-qiehr2 load.md
ok   three of the four case merges are among the day's 24
ok   rule_ids reads the brief's bracket form
ok   43 policies loaded
ok   git-glob scopes a top-level test under tests/**/*.py
ok   sandbox has no network
ok   sandbox clears the environment
ok   telemetry and update check off
ok   only planted secrets set
ok   home is the scratch bind
ok   stub conflicting marks rule 1 only
ok   stub span is verbatim
ok   stub conforming marks none
ok   stub planted values are the harness's
ok   parse_json keeps the trailing note apart
ok   parse_json on garbage
ok   state_keys shows URLs and elides other values
ok   state_keys elides a URL with a query
ok   wrap_md wraps prose only
0 failures
```

## `maintainers.py selftest`: 7 cases

```text
ok   shares sorted by count
ok   bus factor of 5/3/2 is 1
ok   bus factor of 3/3/2/2 is 2
ok   one account is 1
ok   labels never print the login
ok   an agent login is marked
ok   wrap_md keeps tables
0 failures
```
