# Spike bh-si8qhh: draft org layer of the rules registry

The TOML document below is the draft. `registry_proto.py` reads the first `toml` fenced block of
this file. It is kept in Markdown so the tree's attest selectors own it.

```toml
# Spike bh-si8qhh: DRAFT org layer of the rules registry. Not read by bh; prototype input only.
#
# The org layer holds rules that apply to every hive of the org (HQ / fleet). It names change
# classes by generic globs and carries judgment rules (review-attestation items) and reminders.
# It may carry deterministic rules only as *bindings a repo layer must provide*: a deterministic
# gate verdict is keyed by the tree, so whatever decides it must be in the tree (see the spike,
# Evidence E8). A repo layer pins this file by digest (`extends.digest`) and may tighten any rule
# here, never loosen or drop one.

schema = 1
layer = "org"
org = "beadhive"

# ---------------------------------------------------------------------------------------------
# Change classes. `status` uses git's single-letter name-status (A, M, D, T) as produced by the
# impact resolver's GitTreeDiff (`--no-renames`, so a move is a D plus an A). `R` is the
# registry's own derived status: a D and an A of the same blob id in one change (an exact move).
# Globs are git-glob (`**/` is zero or more directories, `*` never crosses `/`).
# ---------------------------------------------------------------------------------------------

[[class]]
id = "adr"
status = ["A", "M"]
paths = ["docs/design/*-adr.md", "docs/design/*-adr-*.md"]

[[class]]
id = "deleted-or-moved"
status = ["D", "R"]
paths = ["**"]

[[class]]
id = "any-change"
status = ["A", "M", "D", "T", "R"]
paths = ["**"]

# ---------------------------------------------------------------------------------------------
# Rules. `source = "adr"` takes level, statement, scope and evidence from the ADR's Policies
# entry with the same id; the registry adds only where and how it is enforced. A rule with
# `source = "registry"` carries its own text (a draft rule whose ADR is not written yet).
# `enforce` is one of: repo-policy (the deterministic key), probe (change-dependent tests under
# the enforcing guard), precheck, attest (review-attestation item), reminder (brief / skill).
# ---------------------------------------------------------------------------------------------

[[rule]]
id = "INV-7"
source = "adr"
adr = "docs/design/repo-invariants-policies-adr.md"
on = ["any-change"]
enforce = "reminder"
deliver = ["brief:developer", "brief:dispatcher", "skill:bh:developer"]

[[rule]]
id = "INV-8"
source = "adr"
adr = "docs/design/repo-invariants-policies-adr.md"
on = ["any-change"]
enforce = "reminder"
deliver = ["brief:developer", "brief:reviewer"]

[[rule]]
id = "CFG-7"
source = "adr"
adr = "docs/design/config-change-policies-adr.md"
on = ["new-config-key"]   # class bound by the repo layer
enforce = "attest"

[[rule]]
id = "CFG-8"
source = "adr"
adr = "docs/design/config-change-policies-adr.md"
on = ["new-config-key"]
enforce = "reminder"
deliver = ["brief:dispatcher", "skill:bh:merger"]

[[rule]]
id = "REV-draft-1"
source = "registry"
level = "MUST"
statement = "MUST: an ADR or a decision bead gets one unanchored independent review before it is accepted."
on = ["adr"]
enforce = "attest"
evidence = "bh-5og32i"
note = "Placeholder until bh-riiyoo writes the REV ADR; the epic records that the first ADR review missed 4 must-fixes an unanchored review found."

[[rule]]
id = "INT-draft-1"
source = "registry"
level = "MUST"
statement = "MUST: before a tracked file is deleted or moved, scan every unlanded wt/ branch that touches it and record the transition for each."
on = ["deleted-or-moved"]
enforce = "attest"
evidence = "bh-i56225"
note = "Placeholder until bh-4c60i8 writes the INT ADR; precedent is the A1.8 deletion transition of the generated-artifacts ADR."
```
