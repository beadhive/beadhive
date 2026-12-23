# Spike bh-qiehr2: draft judgment part of the repo rules registry (hive bh)

The TOML document below is the draft. `attest_proto.py` reads the first `toml` fenced block of
this file. It is kept in Markdown so the tree's attest selectors own it. It extends the repo
layer drafted by `bh-si8qhh` (`../bh-si8qhh/registry.repo.md`) with what the review
attestation gate needs: which rules become review items, who answers each one, and the waiver
signer. It is not read by bh.

```toml
# Spike bh-qiehr2: DRAFT. Prototype input only (attest_proto.py).

schema = 1
layer = "repo"
hive = "bh"

# Policy ADRs, read by git revision so the prototype is reproducible without the worktrees.
# None of them is on main yet: INV, CFG and TRU are in container bh-5og32i at a880ab53e; INT is
# on bead bh-4c60i8 at 9512bd554 (Proposed, under review).
[[source]]
adr = "docs/design/repo-invariants-policies-adr.md"
rev = "a880ab53e"

[[source]]
adr = "docs/design/config-change-policies-adr.md"
rev = "a880ab53e"

[[source]]
adr = "docs/design/trust-validator-release-ordering-policies-adr.md"
rev = "a880ab53e"

[[source]]
adr = "docs/design/integration-drift-policies-adr.md"
rev = "9512bd554"

# Who may answer an item. `seats` are role prefixes; an answer by any other seat is refused.
# `machine` items are written by bh itself from the attest ledger, never by a seat.
[answerers]
reviewer = ["rev/"]
independent-reviewer = ["rev/"]
plan-reviewer = ["rev/", "plan/"]
machine = ["bh"]

# Every deterministic ADR rule (enforcement `repo-policy test`) whose scope matches becomes a
# machine item: bh records the verdict of the check that enforces it at this tree, so approve
# cannot pass a tree whose deterministic checks never ran (the bh-0c2k1i.5 silent skip).
[machine]
from_deterministic_adr_rules = true

# The operator waiver. A waiver is an SSH signature (ssh-keygen -Y sign) by the operator key
# over the canonical waiver payload, in this namespace. The real loader reads the signer from
# the integration base, never from the candidate tree; the prototype takes it as an argument.
[waiver]
namespace = "bh-review-waiver@v1"
principal = "operator"

# `narrow` names an optional content detector that must also hold, so an item whose ADR scope
# is wide fires only when the change has the content the rule is about (attest_proto.py,
# Detectors): `config-schema-delta` (the change adds a config key or widens an enum in the
# current config schema), `validator-paths` (the scoped path is in VALIDATOR_TOOLING_PATHS at the
# base, or is the verdict workflow), `clock-read-added` (the scoped file gains a wall-clock read
# or a sleep).
# ---------------------------------------------------------------------------------------------
# Items from the ADRs: every `review-attestation item` entry. Level, statement and scope come
# from the ADR entry; the registry adds only who answers. A loader refuses an item whose ADR
# entry is not a review-attestation item.
# ---------------------------------------------------------------------------------------------

[[item]]
id = "INV-4"
source = "adr"
answer = "reviewer"

[[item]]
id = "INV-6"
source = "adr"
narrow = "clock-read-added"
answer = "reviewer"

[[item]]
id = "CFG-3"
source = "adr"
answer = "reviewer"

[[item]]
id = "CFG-6"
source = "adr"
narrow = "config-schema-delta"
answer = "reviewer"

[[item]]
id = "CFG-7"
source = "adr"
narrow = "config-schema-delta"
answer = "reviewer"
note = "The reviewer attests that the plan orders the set after every reader upgrades; the set itself is the operator's (CFG-9)."

[[item]]
id = "CFG-11"
source = "adr"
narrow = "config-schema-delta"
answer = "reviewer"

[[item]]
id = "TRU-3"
source = "adr"
narrow = "validator-paths"
answer = "reviewer"

[[item]]
id = "TRU-4"
source = "adr"
answer = "reviewer"

[[item]]
id = "TRU-6"
source = "adr"
answer = "plan-reviewer"
note = "The ADR has the plan reviewer attest it at kickoff and the change reviewer bounce a change whose plan lacks it."

[[item]]
id = "INT-4"
source = "adr"
answer = "plan-reviewer"

[[item]]
id = "INT-6"
source = "adr"
answer = "reviewer"

# ---------------------------------------------------------------------------------------------
# Draft items whose ADR is not written yet (bh-riiyoo, review and decision policies). Each has
# its own text; `when` is a scope in the ADR's terms (git-glob paths, change types), and may
# also name bead labels or a title prefix.
# ---------------------------------------------------------------------------------------------

[[item]]
id = "REV-draft-1"
source = "registry"
level = "MUST"
statement = "MUST: an ADR or a decision bead gets one unanchored independent review before it is accepted, by a reviewer that was not given the author's framing."
when = { paths = ["docs/design/*-adr.md", "docs/design/*-adr-*.md"], changes = ["add", "modify"], title_prefix = "Decision:" }
answer = "independent-reviewer"
evidence = "bh-vzvy5c"

[[item]]
id = "REV-draft-2"
source = "registry"
level = "MUST"
statement = "MUST: every count or measurement a design or spike document states carries its evidence level, and the reviewer reproduces at least one of them."
when = { paths = ["docs/design/**/*.md", "docs/spikes/**/*.md"], changes = ["add", "modify"] }
answer = "reviewer"
evidence = "bh-vzvy5c"

[[item]]
id = "RAT-draft-1"
source = "registry"
level = "MUST"
statement = "MUST: the fix for a red seen later than submit classifies the failing test (whole-repo invariant, change-dependent guard failure, pinned value, or timing and behaviour) and ratchets it as bh-si8qhh R4 says."
when = { labels = ["ratchet:repo-policy"] }
answer = "reviewer"
evidence = "bh-qxzifj.4"
```
