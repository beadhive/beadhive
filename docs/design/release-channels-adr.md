# Release channels ADR — `stable` and `latest`, per-channel bd floors, the channel stamp

**Status:** **Accepted 2026-12-17** (operator, PST). The operator's answers to the eight open
decisions are recorded in [Open decisions](#open-decisions-for-the-operator) ·
**Date:** 2026-12-17 · **Bead:** `bh-4uklvq` · **Epic:** `bh-lo4cy0` (the release Rust `bh`
becomes the default install, and the Nix stable/latest channels) ·
**Amends (on acceptance):** [release-channel-branches-adr.md](release-channel-branches-adr.md),
whose "What this does not settle" left open who promotes `stable` and on what trigger, and which
had one toolchain per release ·
**Supersedes:** nothing ·
**Amendments:** [Amendment 1](#amendment-1--od4-the-stable-ruleset-and-its-one-github-app-bypass-proposed)
(OD4: a `stable` ruleset whose one bypass is a GitHub App), **Proposed 2026-12-18, not accepted** ·
**Related:** [rust-front-end-python-payload-adr.md](rust-front-end-python-payload-adr.md)
(amendment A12: the *standalone* and *wheel* install channels),
[UPGRADING.md](../UPGRADING.md#prepared-bd-134--140--the-store-migration-not-run) (the bd
1.4.0 migration runbook), [DOLT.md](../DOLT.md),
[`bh-wu4iq3` rehearsal and pin checklist](../spikes/bh-wu4iq3-bd-1-4-0-migration-rehearsal.md),
[`bh-2jtgy2` test lane](../spikes/bh-2jtgy2-bd-1-4-0-test-lane.md)

This record decides five things the install-and-channels epic needs before its channel beads
can start: what `stable` is and who moves it, the bd policy of each channel, how a `bh` knows
which channel it came from, when Dolt becomes optional on `latest`, and which install routes
follow which channel. Facts below were read on 2026-12-17 from `main` at `ac3fdbee5` and from
`origin`, and each says where it came from.

## Contents

- [Context](#context)
- [Decision summary](#decision-summary)
- [Decision 1 — `stable` is a promoted branch: operator-run, audited, soaked, fast-forward only](#decision-1--stable-is-a-promoted-branch-operator-run-audited-soaked-fast-forward-only)
- [Decision 2 — one release carries both channels' toolchains; per-channel bd floors](#decision-2--one-release-carries-both-channels-toolchains-per-channel-bd-floors)
- [Decision 3 — bh knows its channel from a build-time stamp set by the flake output](#decision-3--bh-knows-its-channel-from-a-build-time-stamp-set-by-the-flake-output)
- [Decision 4 — Dolt on `latest` becomes optional only on a GO from the spike](#decision-4--dolt-on-latest-becomes-optional-only-on-a-go-from-the-spike)
- [Decision 5 — only the flake has channels; every other route follows each release](#decision-5--only-the-flake-has-channels-every-other-route-follows-each-release)
- [Consequences](#consequences)
- [Open decisions for the operator](#open-decisions-for-the-operator)
- [Beads to depend on or amend](#beads-to-depend-on-or-amend)
- [Amendment 1 — OD4: the `stable` ruleset and its one GitHub App bypass (proposed)](#amendment-1--od4-the-stable-ruleset-and-its-one-github-app-bypass-proposed)

## Context

### The operator's channel matrix (2026-12-16, PST, on `bh-lo4cy0` and this bead)

| Channel | bh | Dolt | bd |
|---|---|---|---|
| `stable` | the Rust binary (`packages.bh-native`, wheel channel) | pinned Dolt (2.7.7 today) | 1.3.4 |
| `latest` | the Rust binary (`packages.bh-native`, wheel channel) | pinned Dolt at or above bd 1.4.0's floor (>= 2.6; 2.7.7 qualifies) | 1.4.0 |

Sequencing, as directed: `stable` is promoted to v0.49.8 first (pure-Python `bh`, bd 1.3.4) as
the bd 1.3.x refuge. The Rust binary reaches both channels through `bh-n2g8zj`'s release
(`latest` at release, `stable` at its next promotion). bd 1.4.0 reaches `latest` only through
the cutover pin bead `bh-evydg6`, released on cutover day. **`stable` never takes bd 1.4.0.**

### What exists today

- **Both channel branches exist on `origin`.** `git ls-remote` on 2026-12-17: `latest` is
  `2f8ef4986` (v0.49.8, tagged 2026-12-16 20:44Z) and `stable` is `61cede37f` (v0.20.2, tagged
  2026-09-30). The epic's description says only `latest` exists; that is not so. `stable` was
  seeded by `bh-7daa6.4`, promoted at least once since, and last moved to v0.20.2. v0.20.2 is
  an ancestor of v0.49.8 (`git merge-base --is-ancestor`), so the operator's first promotion is
  a fast-forward.
- **The promotion workflow exists.** `.github/workflows/promote-stable.yml` fast-forwards
  `stable` to a named version after checking that the tag is on `origin`, is annotated, is
  live and not yanked on PyPI, and passes `scripts/check-channel-toolchain.py --verify-bh`. It
  refuses a rewind. It has no soak check, and it accepts both `workflow_dispatch` and a
  `repository_dispatch` from any token with `contents: write`, so an agent holding such a token
  can promote ([Amendment 1](release-channel-branches-adr.md#amendment-1--bh-7daa65-finding-no-ruleset-matches-no-tofu-change-needed-to-unblock-ci)
  of the branches ADR names this: "what the dispatch path removes is the human").
- **`latest` moves on every published release.** `release.yml`'s `latest` job runs after
  `publish`, applies the same toolchain check, and fast-forwards. It never touches `stable`.
- **One toolchain per release.** `check-channel-toolchain.py` requires exactly one Beads
  derivation in `flake.nix`, agreeing with `docker/toolchain-metadata.json`, at or above
  `MINIMUM_BEADS_VERSION = (1, 3, 0)`. The pin is bd 1.3.4.
- **bh's own bd floors are 1.3.0.** `src/beadhive/bd_floor.py` `MIN_ATOMIC_CLAIM_BD = (1, 3, 0)`
  refuses a claim below it by name; `bd_version.RELEASED_BD_ADVICE` says "a released bd 1.3.x,
  1.3.0 or newer"; the beads client's `MIN_BD_VERSION` and the Rust session's are `(1, 3, 0)`.
  DOLT.md tested Dolt 2.7.7 with bd 1.3.4 and says "use bd 1.3.4".
- **1.4.0-only operations already degrade by capability.** `operation_matrix_v1.json` has 69
  rows. Five carry `api_ready_when.capability` with `since: 1.4.0`: `work.lease.heartbeat`
  (`issues.heartbeat`), `work.lease.reclaim` (`issues.reclaim`), `work.blocked.list`
  (`blocked.list`), `work.issue.batch-get` (`issues.batchGet`) and `work.molecule.advance`
  (`issues.advanceMolecule`). `BeadsSession._require_or_cli` raises `CliCompatibilityRequired`
  naming the rows before any request when the server does not advertise the capability, and
  the caller takes the CLI route. Each row's evidence says bd 1.3.4 advertises none of them.
- **The flake's outputs** are `default` (the toolchain: bd, Dolt, gh, git-workspace, procps,
  git, uv, just; no `bh`), `bh` (pure-Python `bh` from `uv.lock`), `beads`, `image` and
  `metadata`. `bh-n2g8zj` adds `bh-native`.
- **bd 1.4.0 is decided, not yet cut over.** The operator said GO on `bh-sdm68x` on 2026-12-16.
  The cutover is molecule `bh-or9z8t`; the pin change is `bh-evydg6`. The store migration is
  one-way (schema v66 to v74) and a 1.3.4 bd refuses a migrated store.

### The release cadence

21 tags from v0.44.0 (2026-12-03) to v0.49.8 (2026-12-16): 13.2 days, median gap 0.27 days,
widest gap 2.92 days (`git for-each-ref --sort=creatordate 'refs/tags/v0.4[4-9]*'`). The
branches ADR's rot check fires when the oldest unpromoted release is more than 14 days old
(`release.channel_stale_days`, its Amendment 2). `stable` at v0.20.2 is the condition that
check exists to report.

### Two meanings of "channel"

Amendment A12 of the Rust front-end ADR, and `crates/beadhive/src/wheel.rs`, use *channel* for
how the native `bh` finds its Python payload: the **standalone** channel (a per-version payload
under `~/.beadhive/payload/<version>`) and the **wheel** channel (the payload is the Python
environment that owns the binary). This ADR is about **release channels**, `stable` and
`latest`. They are independent: the flake's bundles use the wheel install channel on both
release channels. In code and config the release one is always spelled `release_channel`,
never bare `channel`.

### The problem this ADR has to solve

Channels are fast-forward-only pointers at release tags, and release tags come from one linear
`main`. Once `bh-evydg6` lands, every later tag pins bd 1.4.0. A `stable` that may only
fast-forward to tags, and must never take bd 1.4.0, then cannot move past the cutover release
unless the bd difference between the channels lives somewhere other than "which commit".
Decision 2 places it.

## Decision summary

| # | Decision | Recommendation |
|---|---|---|
| 1 | What `stable` is | The existing branch, moved only by the operator through `promote-stable.yml`; fast-forward only; a soak of at least 7 days on `latest`; every promotion audited; rollback is forward |
| 2 | Per-channel bd policy | One release carries both channels' toolchains as separate flake outputs. `stable`: bd 1.3.4 pinned, >= 1.3.4 hard, never 1.4.x. `latest`: bd 1.4.0 pinned from the cutover release, 1.4.0 suggested, 1.3.4 still works; 1.4.0-only paths degrade by server capability |
| 3 | How bh knows its channel | A build-time `release_channel` stamp written by the flake's channel output; unstamped builds count as `latest` for advice; `check-channel-toolchain.py --channel` enforces each channel's floors |
| 4 | Dolt on `latest` | Required until the Dolt-optional spike (`bh-va1opi`, decision `bh-m5h52e`) says GO; then optional only for a hive routed to a remote BDP instance. Never on `stable` |
| 5 | Install routes | Only the Nix flake has channels. The installer, Homebrew, cargo binstall and PyPI follow each release, which is `latest`'s cadence |

## Decision 1 — `stable` is a promoted branch: operator-run, audited, soaked, fast-forward only

### Decision

`stable` stays the branch the branches ADR defined. It names a released version that has
proven itself on `latest`, and moves only when the operator promotes it.

- **Who.** The operator, and only the operator. `promote-stable.yml` keeps `workflow_dispatch`
  and drops the `repository_dispatch` trigger. Its job runs in a GitHub environment
  (`stable-channel`) whose required reviewer is the operator, so every promotion through the
  workflow waits for the operator's approval in GitHub, which records who approved and when. No
  agent seat dispatches or approves it. An agent may prepare the promotion (the soak evidence
  below) and ask. The environment gates the workflow, not the branch: `stable` has no ruleset,
  so a token with `contents: write` can still push it directly. A `stable` ruleset is an open
  operator decision (see [docs/RELEASE-BUMP.md](../RELEASE-BUMP.md#what-the-environment-does-not-cover)).
- **What it may name.** An annotated release tag that is on `origin`, live and not yanked on
  PyPI, and whose `stable` toolchain passes `check-channel-toolchain.py --channel stable`
  (Decision 3). These are today's checks plus the channel argument.
- **The soak.** At least **7 days** between the version's GitHub release `published_at` and the
  promotion; the workflow reads `published_at` and refuses a younger version. Before
  dispatching, the operator also confirms two things the workflow cannot check: the factory
  has run the version (or a later one in the same minor line), and no open regression bead
  names it. `docs/RELEASE-BUMP.md` carries this as a checklist.
- **Waiver.** An optional `soak_waiver` input with a written reason lets the operator promote
  a younger version, for a fix release or for the first seed. The reason is written to the
  step summary.
- **Audit.** The environment's deployment history (approver and time) and the run's step
  summary: the requested version, the previous `stable`, the release's `published_at`, the
  soak age or waiver reason, the toolchain check output, and the actor.
- **Fast-forward only.** Unchanged from the branches ADR's Decision 1: the workflow refuses a
  rewind and never force-pushes.
- **Rollback is forward.** A bad release on `stable` is answered by a fix release, promoted
  with a waiver if it cannot wait 7 days. A user who needs an older version now pins its tag
  (`v<version>#stable`, or `#default` on a tag before the bundles) or uses
  `nix profile rollback`. Moving `stable` backwards (deleting and re-creating the branch)
  stays out of band: an operator act, recorded as an amendment here.

The first promotion is the operator's sequencing step: `stable` to v0.49.8. v0.49.8 has no
per-channel outputs yet, so Decision 3 says how the check handles it, and
[OD3](#open-decisions-for-the-operator) records that the soak was waived.

### Rationale

- The branches ADR already settled forward-only movement, the branch shape and the rot check;
  what it left open is the trigger and the authority. A promotion is a judgement that a
  release has proven itself, so it belongs to the operator, the same as a release.
- A GitHub environment with a required reviewer stops every run of the workflow for the
  operator, a dispatch from an agent included, and dropping `repository_dispatch` removes the
  token-only path through the workflow that Amendment 1 named. It does not stop a direct push:
  `stable` has no ruleset, so a token with `contents: write` can move the branch without the
  workflow. Closing that is an open operator decision (a `stable` ruleset), not part of OD4.
- 7 days spans about ten releases at the current cadence, so the factory has run the candidate
  under real load and later releases have had time to expose a regression in it. A weekly
  promotion stays under the 14-day rot alarm, so a promoted-on-schedule `stable` never trips
  it. `published_at` is the right clock: a tag exists before its release publishes.

### Alternatives

| Alternative | Why not |
|---|---|
| Promote automatically after N days | The branches ADR rejected it: a promotion is a judgement, and a timer that promotes is a release run that promotes |
| Let agents promote (today's `repository_dispatch`) | The epic requires operator-run promotion; a token-only path removes the human |
| No soak; the operator judges each time | The minimum makes "proven" mean the same thing every time and is checkable; the waiver covers the exceptions |
| A longer soak (14 days) | Equal to the rot alarm, so every on-time promotion would arrive with the alarm already firing |
| Allow demotion as a verb | The branches ADR's Decision 1: it would need a force-push exception, and users who took the version cannot be un-given it |

### Consequences

- `promote-stable.yml` changes (`bh-j7geev`): the `repository_dispatch` trigger goes, the
  environment, the soak check, the waiver input and `--channel stable` come in.
- The `stable-channel` environment and its required reviewer are repository settings in
  `beadhive/infra`, not this repo. A bead there is needed; see
  [Beads to depend on or amend](#beads-to-depend-on-or-amend).
- `stable` lags `latest` by at least a week, on purpose.

## Decision 2 — one release carries both channels' toolchains; per-channel bd floors

### Decision

**The bd difference lives in the flake outputs, not in the commit.** From the release that adds
the channel bundles onwards, every release's `flake.nix` has two bundles:

- `packages.<system>.stable`: `bh-native`, bd **1.3.4**, pinned Dolt, and the rest of the
  toolchain;
- `packages.<system>.latest`: `bh-native`, bd **1.3.4 until the cutover release, then 1.4.0**,
  pinned Dolt (>= 2.6; 2.7.7), and the rest of the toolchain.

`stable` stays a pure fast-forward pointer at release tags, and still never takes bd 1.4.0,
because the bd it installs is the `stable` bundle's. `bh-evydg6` moves only the `latest`
bundle's pin and keeps the 1.3.4 derivation for `stable`.

**The floors.**

| | `stable` | `latest` |
|---|---|---|
| bd the bundle pins | 1.3.4 | 1.3.4, then 1.4.0 from the cutover release (`bh-evydg6`) |
| Toolchain check refuses (Decision 3) | bd < 1.3.4, and bd >= 1.4.0 | bd < 1.3.4; from the cutover release on, bd < 1.4.0 (`bh-6u4a3q`), so `latest` never moves back |
| Toolchain check warns | | bd < 1.4.0, until the cutover release |
| `bh` refuses at run time | a bd below 1.3.4, by name | a bd below 1.3.4, by name |
| `bh` advises at run time | nothing about 1.4.0 | bd < 1.4.0: "1.4.0 is suggested", with a link to the migration runbook, once the cutover release ships |
| A 1.3.x bd against a store at schema v74 | refused (correctness) | refused (correctness) |

The run-time hard floor is the same on both channels: `MIN_ATOMIC_CLAIM_BD` becomes
`(1, 3, 4)` and `RELEASED_BD_ADVICE` names 1.3.4 ([OD5](#open-decisions-for-the-operator)). The
two channels differ at run time only in the advice, which is why `bh` needs to know its
channel (Decision 3). The v74 refusal is not a channel floor: it is the store's schema
deciding which bd can open it, and it applies everywhere.

**What still works with bd 1.3.4 on `latest`.** Everything that works today. All CLI-routed
operations; every API route in the 1.3.0 operation matrix; claims, gates, merge slots, hive
sync and the writer fence on a v66 store. The five 1.4.0 rows take their CLI route. A 1.3.x bd
loses the speed of those five API routes and anything that needs a v74 store; it does not lose
a command.

**How a 1.4.0-only optimization degrades or refuses.** By server capability, never by version
string, using the mechanism the five rows already use:

1. The optimization is a row in `operation_matrix_v1.json` with
   `api_ready_when.capability` (the token the bd server advertises in its `/v0` context),
   `since` and evidence.
2. The session method calls `_require_or_cli(capability)`. A server without the token gets
   `CliCompatibilityRequired` before any request, naming the rows, and the caller takes the
   named CLI route.
3. If an optimization has no fallback route, it refuses with `CapabilityMissing`, naming the
   capability, and says which bd provides it. It never compares `bd version` to `1.4.0`.

Version strings are used for exactly two things: the hard floor (1.3.4) and the advice text.
A CLI-only 1.4.0 feature, if bh ever uses one, is detected the same way where bd offers a
probe (the subcommand or flag the binary reports); where bd offers none, the version fallback
is named as such in the code, with a test.

### Rationale

- **It is the only model that serves the operator's sequencing without a second release
  line.** The Rust binary must reach `stable` "at its next promotion" after `bh-n2g8zj`
  releases, whether that release is before or after the cutover. Freezing `stable` at the last
  pre-cutover release only does that if `bh-n2g8zj` wins the race.
- **The code already supports both.** `bh-h4a82k` made every 1.4.0 use capability-gated with a
  1.3.4 fallback, and production ran 1.3.4 against that code. Keeping 1.3.4 working after the
  cutover continues the status quo; it builds nothing new.
- **The requirement implies it.** Per-channel floors read from a channel stamp only make sense
  if one build can be on either channel. If the channels were different code lines, each
  would carry its own constants.
- **Capability, not version.** A server's capabilities say what it serves; a version string
  says what a release was meant to serve. bd backports, forks and the BDP successor to `/v0`
  will break version reasoning, and the `/v0` client is temporary (`bh-h4a82k`'s operator
  decisions). The [test lane](../spikes/bh-2jtgy2-bd-1-4-0-test-lane.md) and each gated row's
  evidence prove the gating against real bd 1.4.0 and 1.3.4 servers.
- **1.3.4 as the hard floor.** It is the version tested with Dolt 2.7.7 (DOLT.md: "use bd
  1.3.4"), the production pin, and the operator's `stable` minimum.

### Alternatives

| Alternative | Why not |
|---|---|
| **A. Freeze `stable` at the last pre-cutover release** | No second toolchain to maintain, but `stable` stops moving at the cutover; the Rust binary reaches it only if `bh-n2g8zj` releases first; fixes never reach the refuge; the rot alarm fires forever |
| **B. A maintenance branch for the 1.3.x line**, `stable` following its patch tags | Two release lines, backports, version numbers that interleave with `main`'s, and `release.yml`'s `latest` job would try to move `latest` to maintenance tags and refuse them as non-fast-forward |
| Per-channel bd chosen by branch name | A flake cannot see the ref it was fetched by, and a channel branch points at the same commit as its tag |
| Refuse 1.3.x on `latest` (as `bh-evydg6` item 6 is written) | Breaks `stable` the day it is promoted past the cutover, contradicts "1.4.0 suggested", and is a version-string refusal; the schema refusal already protects a migrated store |
| Version-gated optimizations (`if bd >= 1.4.0`) | Wrong for backports and forks, and duplicates the capability gates that exist |

### Consequences

- `main` keeps bd 1.3.4 working for as long as `stable` exists. After the cutover the test
  lanes reverse: the default lane runs bd 1.4.0, and a 1.3.4 lane (today's `test-bd-next`
  machinery pointed at the previous version) keeps `stable`'s bd covered.
- `bh-evydg6` changes shape: items 1, 5, 6, 7 and 8 of the pin checklist become per-channel or
  stay put. See [Beads to depend on or amend](#beads-to-depend-on-or-amend).
- `docker/toolchain-metadata.json` and `tests/test_flake_toolchain.py` describe two bd rows.
  The Docker image follows `latest`.
- The 1.3.x refuge needs an end condition; [OD7](#open-decisions-for-the-operator) defers it
  to after the cutover.

## Decision 3 — bh knows its channel from a build-time stamp set by the flake output

### Decision

- **The flake output name is the channel.** `packages.<system>.stable` and `.latest` build
  `bh-native` with `release_channel` set to `stable` or `latest`. The branch picks the
  release; the output picks the channel. `github:beadhive/beadhive/stable#stable` and
  `github:beadhive/beadhive/latest#latest` are the two documented installs. What `#default`
  means is [OD6](#open-decisions-for-the-operator): it stays on bd 1.3.x.
- **The stamp.** One value, `stable` or `latest`, written at build time by the channel output
  into the payload the bundle installs (a data file in the `beadhive` package). It sits where
  the floors live, in the Python payload today, and moves with them when they port to Rust
  (then a compile-time `option_env!` from the same build input). Every build other than the
  two channel outputs is **unstamped**. An unknown value is treated as unstamped and reported
  by `bh doctor`.
- **Readers.**
  - The run-time floor (`bd_floor`) does not read it: the hard floor is the same on both
    channels.
  - The advice (`bd_version`, `setup.version_advice`, `bh setup check`, `bh doctor`) reads it:
    `stable` advises "a released bd 1.3.x, 1.3.4 or newer" and never mentions 1.4.0; `latest`
    and unstamped advise 1.4.0 once the cutover release ships.
  - `bh --version` (its JSON form) and `bh doctor` show the release channel.
- **Not configurable.** No config key or environment variable sets the channel. Silencing the
  advice may be a config option (an opt-out like other defaults); a floor is never one.
- **`scripts/check-channel-toolchain.py` enforces each channel's floors.**
  - A required `--channel {stable,latest}`. `release.yml`'s `latest` job passes `latest`;
    `promote-stable.yml` passes `stable`.
  - It finds the channel bundle's bd derivation and applies Decision 2's table: `stable`
    refuses below 1.3.4 and at 1.4.0 or above; `latest` refuses below 1.3.4 and warns below
    1.4.0 (from the cutover release, refuses below 1.4.0). Today's checks (metadata
    agreement, the release-bound URL and assets, exactly one bd per bundle) apply per bundle.
  - `--verify-bh` builds `.#<channel>` at the tag and checks that `bh --version` equals the
    project version and that the stamp equals the channel.
  - **A tag without channel bundles** (every tag up to the one that adds them, v0.49.8
    included) is checked in the legacy single-derivation form against the `stable` floors
    when `--channel stable` is given (1.3.4 <= bd < 1.4.0), and against today's floor when
    `--channel latest` is given. That is what lets the operator seed `stable` at v0.49.8.

### Rationale

- A stamp is the only signal that is right on both channels: the same commit is on both, the
  flake cannot see its ref, and the bd version on `PATH` is what the advice is about, so it
  cannot also be the evidence.
- The output name is already the user's choice at install time, so the stamp records a choice
  the user made rather than one bh guesses.
- Unstamped builds behave as `latest` because every non-flake route installs the newest
  release the moment it publishes (Decision 5), which is what `latest` means.
- A runtime override would let a `stable` install claim to be `latest` and advise a one-way
  store migration, or the reverse.

### Alternatives

| Alternative | Why not |
|---|---|
| Output names alone, no stamp | The toolchain would differ, but bh could not tell, and would advise bd 1.4.0 to `stable` users, whose bundle pins 1.3.4 and whose store a 1.4.0 bd would need to migrate |
| A config key or environment variable | Can be wrong, drifts from what is installed, and survives a reinstall onto the other channel |
| Derive the channel from the bd found | Circular: the bd is what the advice is about |
| Separate release artifacts per channel | Doubles the release matrix for a difference of one advice string |

### Consequences

- `bh-n2g8zj` builds `bh-native` twice (once per channel, differing by the stamp) or once with
  a cheap stamped wrapper layer; the implementer picks the cheaper. The Rust build is shared.
- `check-channel-toolchain.py` and its tests grow the channel argument and the legacy path
  (`bh-j7geev`; the `latest` refusal at 1.4.0 is `bh-6u4a3q`).

## Decision 4 — Dolt on `latest` becomes optional only on a GO from the spike

### Decision

**Conditional on the verdict of the Dolt-optional spike molecule `bh-va1opi`, decided by the
operator in `bh-m5h52e`.** Nothing in this decision takes effect before that GO.

- **Until the verdict, and on NO-GO:** Dolt is required on both channels. The `latest` bundle
  pins a Dolt at or above bd 1.4.0's floor (>= 2.6; 2.7.7 today), and `stable`'s pins 2.7.7.
  On NO-GO, this decision is withdrawn by an amendment that cites `bh-m5h52e`'s ADR.
- **On GO:** Dolt becomes optional on `latest` for a hive whose beads route to a remote BDP
  instance. `bh setup check` and `bh hive ready` stop requiring a local Dolt for such a hive.
  The implementation molecule filed on GO decides the packaging (the `latest` bundle keeps
  shipping Dolt for local hives, or a Dolt-less output is added), and links its blockers as
  the census names them, Rust-port epics included.
- **Never on `stable`.** The spike is scoped to a remote bd 1.4.0 API and BDP after it;
  `stable` stays on bd 1.3.4 with a local Dolt.

What the spike has to clear, from `bh-va1opi`'s brief: bh drives bd through its CLI, which
needs a local Dolt `sql-server`; the writer fence is Dolt triggers on the local store
(`fence_schema.GUARDED_TABLES`); hive sync pushes Dolt remotes; and the operations with no API
route (gates, set-state, merge slot, config set and unset, history, `dolt push`, `pull` and
`commit`, `sql`, init, bootstrap and backup) stay on the CLI. The census is `bh-bby8tj`; BDP
readiness (protocol status, auth, transport, multi-tenant hosting) is `bh-izbqvj`.

### Rationale

The operator directed the end state (2026-12-15) and also said feasibility is a separate spike.
Writing the direction here, conditionally, lets Decisions 2 and 3 leave room for it (a
`latest`-only capability, a stamp that distinguishes the channels) without deciding it.

### Alternatives

| Alternative | Why not |
|---|---|
| Make Dolt optional now | Feasibility is unsettled; four local-Dolt dependencies are known and the census is not done |
| Optional on both channels | `stable`'s bd 1.3.4 cannot use a remote route |
| Leave Dolt out of this ADR | The epic asks the ADR to state the direction and its condition |

### Consequences

- The `latest` bundle's Dolt pin follows bd 1.4.0's floor, not `stable`'s, so the two may
  differ later. Today both are 2.7.7.
- The GO path adds a third shape to `latest` (local or remote beads); NO-GO adds nothing.

## Decision 5 — only the flake has channels; every other route follows each release

### Decision

| Route | Follows | Ships bd and Dolt? | Stamp | A `stable` user's option |
|---|---|---|---|---|
| Nix flake, `stable#stable` | `stable` | yes: bd 1.3.4, pinned Dolt | `stable` | this route |
| Nix flake, `latest#latest` | `latest` | yes: bd 1.4.0 from the cutover release, pinned Dolt | `latest` | |
| Installer (`beadhive-installer.sh` from a named release) | the release named; the docs name the newest | no | none | download the installer of the version `stable` names |
| Homebrew (`beadhive/tap/beadhive`) | every release (the tap is bumped by `release.yml`) | no | none | none today |
| cargo binstall (`--git`) | the version on the default branch, the newest release (to be confirmed end to end by `bh-8icinn`) | no | none | not verified |
| PyPI (`uv tool install beadhive`) | the newest release | no | none | `beadhive==<version stable names>`, without its toolchain |

The fallbacks (installer, Homebrew, binstall, PyPI) ship no bd, so a channel's main promise,
the bd pin, is not theirs to keep. bh's run-time floor (1.3.4) and the unstamped advice still
apply. A `beadhive@stable` Homebrew formula, a stable installer URL or a stable PyPI index are
deferred, not rejected: revisit when a non-Nix user asks for the 1.3.x refuge.

### Rationale

A channel is a moving pointer plus a toolchain pinned with it. Only the flake has both. The
other routes install `bh` alone, from release artifacts that publish on every release, which is
`latest`'s cadence by construction. Giving them a channel would mean a second set of pointers
(formula, URL, index) to keep in step, for a difference they cannot deliver (the bd pin).

### Alternatives

| Alternative | Why not, for now |
|---|---|
| A `beadhive@stable` Homebrew formula | A second formula bumped by promotion, not release; no user has asked |
| A stable installer URL (`releases/download/stable/...`) | A moving release asset is the moving-tag problem the branches ADR rejected |
| Channel-aware PyPI (a `stable` extra or index) | PyPI has no pointer semantics; a pin is already one line |

### Consequences

- The install docs (`bh-8tsz7p`) say: the Rust release `bh` (installer, Homebrew, binstall) is
  the default and follows each release; the flake is the second supported path, with
  `stable` and `latest`; PyPI is the fallback.
- A non-Nix user who wants the 1.3.x refuge pins a version and installs bd 1.3.4 themselves.

## Consequences

1. `stable` starts moving again, at most weekly and only by the operator, and the rot alarm
   stops firing once it is promoted.
2. Every release from the bundles onwards carries two toolchains; the flake, its metadata and
   its tests grow a second bd row, and `main` keeps bd 1.3.4 covered by a test lane.
3. bd 1.4.0 reaches only the `latest` bundle, only through `bh-evydg6`, and the toolchain check
   keeps it out of `stable` mechanically.
4. A 1.4.0-only optimization is a capability-gated matrix row with a fallback, or a named
   refusal; never a version comparison.
5. bh can say which release channel it came from; nothing a user configures changes that.
6. Dolt stays required everywhere until `bh-m5h52e` says GO.

## Open decisions for the operator

The operator accepted this record on 2026-12-17 (PST) and answered each decision below (comment
of 2026-12-17 18:34 on `bh-4uklvq`). The Options and Recommendation columns are kept as the
record of what was offered; the last column is the decision.

| # | Decision | Options | Recommendation | Operator answer (2026-12-17) |
|---|---|---|---|---|
| OD1 | Where the bd difference between channels lives | (C) two bundles per release; (A) freeze `stable` at the last pre-cutover release; (B) a maintenance branch | **C** (Decision 2). It commits `main` to keeping bd 1.3.4 working while `stable` exists | Two toolchains per release: latest bd 1.4.0, stable bd 1.3.4; both ship the Rust binary. |
| OD2 | The soak | 7 days from `published_at`, with the factory-ran and no-open-regression checklist and a recorded waiver; or another length | **7 days** with the checklist and waiver | Soak before stable promotion is 7 days. |
| OD3 | The v0.49.8 seed | promote now with a waiver; or wait for the soak to end 2026-12-23 13:18 PST (published 2026-12-16 21:18Z) | The operator's call. The existing workflow can promote it today, before `bh-j7geev` lands | Soak waived. `stable` was already fast-forwarded to v0.49.8 (`2f8ef4986`) on 2026-12-16 17:15 PST. |
| OD4 | How "operator-only" is enforced | a `stable-channel` environment with the operator as required reviewer, and drop `repository_dispatch`; or policy only | **The environment**, which needs a `beadhive/infra` change (bh-infra writes go through the Mac session) | Yes. An operator-only GitHub environment gates the promotion workflow; it needs a `beadhive/infra` change, filed and applied via the Mac session (bh-infra writes go through the Mac). |
| OD5 | The hard floor outside `stable` | 1.3.4 on every channel and unstamped build; or 1.3.4 on `stable` only, 1.3.0 elsewhere | **1.3.4 everywhere.** This refuses bd 1.3.0 to 1.3.3 for PyPI, installer and Homebrew users; a user-visible change for the release notes | Yes. Raise the global bd floor from 1.3.0 to 1.3.4. |
| OD6 | What `#default` means once the bundles exist | (a) keeps bd 1.3.x (the `stable` toolchain); (b) an alias of `latest`; (c) an evaluation error naming `#stable` and `#latest` | **(a).** A `nix profile upgrade` of an existing `latest#default` or `stable#default` install must not deliver bd 1.4.0, which needs the one-way store migration; 1.4.0 is an explicit choice of `#latest`. (b) keeps `latest#default` meaning `latest` but delivers 1.4.0 on upgrade; (c) is loud but breaks every existing profile's upgrade | `#default` stays on bd 1.3.x (stable). |
| OD7 | When the 1.3.x refuge ends | a date, the bd 1.3.x upstream end of support, or no `stable` user left | Not needed now. On the trigger, `stable` freezes at its last 1.3.x release (alternative A from then on) and the 1.3.4 test lane retires | Decide after the cutover; target about 30 days after a clean cutover. |
| OD8 | Amending the filed beads to this ADR | as listed below | Amend before `bh-evydg6` lands; `bh-evydg6` is in progress | Yes. Amend the dependent beads (`bh-evydg6`, `bh-j7geev`, `bh-6u4a3q`, `bh-n2g8zj`, `bh-8tsz7p`, `bh-m5h52e`) and file the `beadhive/infra` bead. |

## Beads to depend on or amend

This bead changes no other bead. These are the changes acceptance implies, for the operator or
the planner to make.

| Bead | Today | Under this ADR |
|---|---|---|
| `bh-evydg6` (bd pin to 1.4.0, in progress) | item 1 replaces the flake's bd 1.3.4; items 5 and 6 make bh refuse 1.3.x by name; item 7 raises `MINIMUM_BEADS_VERSION` to 1.4.0; item 8 optionally raises the client's `MIN_BD_VERSION` | item 1 adds 1.4.0 to the `latest` bundle and keeps 1.3.4 for `stable`; item 5 is per channel (Decision 3); item 6 becomes `(1, 3, 4)`, with the v74 refusal keyed on the store's schema; item 7 is `--channel latest` only; item 8 stays `(1, 3, 0)` or `(1, 3, 4)`, never 1.4.0 |
| `bh-j7geev` (stable branch and promotion) | "add the stable channel branch", a new promotion | the branch and `promote-stable.yml` exist: amend the workflow (Decision 1), add `--channel` and the legacy path to the toolchain check (Decision 3), and raise the run-time floor to 1.3.4 (OD5), or file that separately; still waits for acceptance |
| `bh-6u4a3q` (latest suggests 1.4.0) | matches | add: the `latest` toolchain refusal below 1.4.0 from the cutover release; the advice reads the stamp |
| `bh-n2g8zj` (flake `bh-native`) | one `bh-native` output | the `stable` and `latest` bundles with the stamp; or a follow-up bead for them |
| `bh-8tsz7p` (install docs) | links the channel ADR | link this ADR; document `#stable` and `#latest` and Decision 5's table |
| `bh-m5h52e` (Dolt-optional GO/NO-GO) | records an ADR on NO-GO | on either verdict, amend Decision 4 here |
| new, in `beadhive/infra` | | the `stable-channel` environment with the operator as required reviewer (OD4) |

## Amendment 1 — OD4: the `stable` ruleset and its one GitHub App bypass (proposed)

**Status:** **Proposed amendment, 2026-12-18.** Not accepted: acceptance is the operator's, and
until the operator accepts it nothing below is in effect and no GitHub setting changes ·
**Bead:** `bh-aia858` · **Epic:** `bh-qlpgf2` (approved by the operator 2026-12-17) ·
**Implemented by (after acceptance):** `bh-vuwfsf` (the workflow) and a `beadhive/infra` bead
(the App, the secret, the rulesets), applied from the operator's Mac ·
**Amends:** [Decision 1](#decision-1--stable-is-a-promoted-branch-operator-run-audited-soaked-fast-forward-only)
("`stable` has no ruleset ... a `stable` ruleset is an open operator decision") and the
[OD4](#open-decisions-for-the-operator) answer, which it extends from the workflow to the branch.

OD4 made the operator the only one who can promote `stable` *through `promote-stable.yml`*. It left
the branch itself open: any token with `contents: write` can push, force-push or delete
`refs/heads/stable` without running the workflow, and a workflow file pushed on a branch is a second
route around the environment. This amendment closes the branch with two repository rulesets on
`refs/heads/stable`, and reserves the tag names `stable` and `latest` with a third. The only actor
that may move the branch is one dedicated GitHub App whose private key is stored **only** as a
secret of the `stable-channel` environment, so GitHub releases it only to an operator-approved job
running from `main`; the promote job mints a short-lived installation token from it for its one
push. Everything else in Decision 1 stands: operator-dispatched, operator-approved, 7-day soak or a
written waiver, fast-forward only, fail closed. The operator stays the single required reviewer on
`stable-channel` (operator, 2026-12-17, on `bh-qlpgf2`: "keep it for now"); agents never approve a
`stable-channel` deployment.

### Evidence labels and sources

Every external fact carries a label. **[doc]**: read in the cited GitHub documentation or source
on 2026-12-18. **[measured]**: read live, read-only, with `gh api` or `git ls-remote` on
2026-12-18 (names only, no secret values). **[repo]**: read from this repository or from a local
clone of `beadhive/infra` (last commit 2026-09-30, so possibly stale). **[recalled]**: from memory,
not re-verified; treat as a claim for the rehearsal to confirm. **[unverified]**: an open question
the rehearsal must answer before the operator relies on it.

| Id | Source |
|---|---|
| S1 | [Available rules for rulesets](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-rulesets/available-rules-for-rulesets) |
| S2 | [About rulesets](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-rulesets/about-rulesets) (rule layering, push rulesets) |
| S3 | [Creating rulesets for a repository](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-rulesets/creating-rulesets-for-a-repository) (who may bypass) |
| S4 | [REST API endpoints for rules](https://docs.github.com/en/rest/repos/rules) (the ruleset schema, `bypass_mode`, required permission, rules for a branch, ruleset history) |
| S5 | [Managing rulesets for a repository](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-rulesets/managing-rulesets-for-a-repository) (disable, Rule Insights) |
| S6 | [Deployments and environments](https://docs.github.com/en/actions/reference/workflows-and-actions/deployments-and-environments) (environment secrets, deployment branches, admin bypass) |
| S7 | [Managing environments for deployment](https://docs.github.com/en/actions/how-tos/deploy/configure-and-manage-deployments/manage-environments) (auto-creation, deletion) |
| S8 | [Generating an installation access token for a GitHub App](https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/generating-an-installation-access-token-for-a-github-app) |
| S9 | [Making authenticated API requests with a GitHub App in a GitHub Actions workflow](https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/making-authenticated-api-requests-with-a-github-app-in-a-github-actions-workflow) |
| S10 | [Managing private keys for GitHub Apps](https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/managing-private-keys-for-github-apps) |
| S11 | [Suspending a GitHub App installation](https://docs.github.com/en/apps/maintaining-github-apps/suspending-a-github-app-installation) |
| S12 | [Registering a GitHub App](https://docs.github.com/en/apps/creating-github-apps/registering-a-github-app/registering-a-github-app) |
| S13 | [Choosing permissions for a GitHub App](https://docs.github.com/en/apps/creating-github-apps/registering-a-github-app/choosing-permissions-for-a-github-app) and [Permissions required for GitHub Apps](https://docs.github.com/en/rest/authentication/permissions-required-for-github-apps) |
| S14 | `actions/create-github-app-token` at the pinned commit `fee1f7d63c2ff003460e3d139729b119787bc349` (tag `v2.2.2`, resolved through the GitHub API): [README](https://github.com/actions/create-github-app-token/blob/fee1f7d63c2ff003460e3d139729b119787bc349/README.md) and [action.yml](https://github.com/actions/create-github-app-token/blob/fee1f7d63c2ff003460e3d139729b119787bc349/action.yml) |
| S15 | `actions/create-github-app-token`: [README on `main`](https://github.com/actions/create-github-app-token/blob/main/README.md), [PR #411](https://github.com/actions/create-github-app-token/pull/411) (Actions OIDC, merged 2026-11-17 to the `beta` branch) and the [releases](https://github.com/actions/create-github-app-token/releases), read through the GitHub API **[measured]**: the OIDC feature shipped in the **prerelease** `v3.4.0-beta` (2026-11-17; its notes list it) and again in the prerelease `v3.5.0-beta` (2026-12-15). The stable `v3.4.0` (2026-11-18) does not contain it: its notes list only a dependency bump, the PR's commit is not in the tag, and its `private-key` input description has no OIDC fallback. OIDC reached `main` on 2026-12-17 (PR #434), after every stable release so far |
| S16 | [GitHub-hosted runners](https://docs.github.com/en/actions/concepts/runners/github-hosted-runners) |
| S17 | [Workflow syntax for GitHub Actions, `permissions`](https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax#permissions) (the permissions a workflow can grant its `GITHUB_TOKEN`; `workflows` is not one of them) |
| S18 | [Python command line, `-I`](https://docs.python.org/3/using/cmdline.html#cmdoption-I) (isolated mode: implies `-E`, `-P` and `-s`; the script's directory is not prepended to `sys.path`; every `PYTHON*` variable is ignored) |

### What exists today

- **`stable` has no rules in force from any source.** `GET
  /repos/beadhive/beadhive/rules/branches/stable` returns `[]` **[measured]**. The repository has
  one ruleset, `main-protection` (id `18841739`, active), which targets `~DEFAULT_BRANCH` only,
  with rules `deletion`, `non_fast_forward` and `required_signatures` and no bypass actors
  **[measured]**; it is declared in `tofu/github_repos.tf` in `beadhive/infra` **[repo]**.
- **`stable` is at `2f8ef4986` (v0.49.8)** and `latest` at `db13ed387` (`git ls-remote`,
  **[measured]**).
- **The `stable-channel` environment is applied as `docs/RELEASE-BUMP.md` specifies**
  **[measured]**: one required reviewer, the user `briancripe`; prevent self-review off; admin
  bypass off; selected branches with one rule, branch `main`; one environment variable,
  `STABLE_CHANNEL_OPERATOR`; **no environment secrets**.
- **The workflow as it ships in v0.51.0** (`.github/workflows/promote-stable.yml`,
  `scripts/promote-stable.py`) **[repo]**: `workflow_dispatch` only; one job, `promote`, in
  `stable-channel`, with `contents: write` and `actions: read` on the run's `GITHUB_TOKEN`; the
  gate refuses unless `STABLE_CHANNEL_OPERATOR` is set, the run was dispatched by that login from
  `refs/heads/main`, the environment has that login as its only required reviewer with admin
  bypass off and deploys from branch `main` only, and that login approved this run; then the
  version, tag, PyPI, soak and toolchain checks; then a non-forced fast-forward push of `stable`
  with `GITHUB_TOKEN`. It mints no app token.
- **One GitHub App exists in the org, `beadhive-automation`** (Tier 2 in `beadhive/infra`'s
  `docs/design/github-app-tiers.md`) **[repo]**. Its key is a *repository* Actions secret,
  `AUTOMATION_APP_PRIVATE_KEY`, in `beadhive/beadhive` and `homebrew-tap`, so any workflow on any
  branch of this repository can read it. It is the bypass actor of the tap's `main-protection`
  ruleset only.

### Threat model

Each route by which `refs/heads/stable` could move outside an operator-approved promotion, and
the control that closes it once this amendment is applied. "Forward-only" and "promotion-only"
are the two rulesets of the [next section](#the-rulesets).

| # | Route | Today | Control after this amendment | Kind | Evidence |
|---|---|---|---|---|---|
| T1 | A direct push (fast-forward) to `refs/heads/stable` with any token holding `contents: write`: an agent's token, a personal access token, another workflow's `GITHUB_TOKEN`, a `beadhive-automation` installation token. The pushed commit need not exist anywhere yet: the token can push a **new** commit whose parent is the current `stable` tip | succeeds, and every install of `github:beadhive/beadhive/stable#...` then builds that commit | **promotion-only**, rule `update`: "only users with bypass permissions can push". Its bypass list has exactly one actor, the stable App. Neither the GitHub Actions app (`GITHUB_TOKEN`) nor `beadhive-automation` is in it, and neither may ever be added | ruleset | S1, S4 [doc] |
| T2 | A force-push (a rewind) | succeeds | **forward-only**, rule `non_fast_forward`, with **no** bypass actors, so it binds the stable App too: bypass is granted per ruleset ("the actors that can bypass the rules in this ruleset", S4) and the rules of all rulesets on a ref aggregate (S2). Everyone else is also stopped by `update` | ruleset | S2, S4 [doc]; that a bypass of one ruleset does not reach another is the documented model, to be confirmed in rehearsal step R7 |
| T3 | Deleting `stable`, or re-creating it after a deletion | succeeds | **forward-only**, rules `deletion` and `creation`, no bypass actors. Demotion by delete-and-recreate (Decision 1) stays possible only as an operator act that first disables forward-only | ruleset | S1, S4 [doc] |
| T4 | A workflow file pushed on a branch, the second route around the environment: (a) a branch copy of `promote-stable.yml` dispatched with `--ref <branch>`; (b) a new workflow on a branch that pushes `stable` with its `GITHUB_TOKEN`; (c) a branch workflow that mints a `beadhive-automation` token from the repository secrets | (a) refused by the deployment branch policy; (b) succeeds; (c) succeeds if `beadhive-automation` is installed on this repository with `contents: write` (not checked) | (a) **environment**: deployment branches are matched against the run's `GITHUB_REF` and only `main` passes, so the job never starts and is never given the environment's secret (S6). The gate's own `ref` check is defense in depth only, since a branch copy can delete it. (b) and (c) **promotion-only** `update`: neither token is a bypass actor. The stable App's key is not a repository secret, so no branch workflow can mint the one token that bypasses | environment + ruleset | S6 [doc] |
| T5 | A pull-request or other non-`main` run whose job references `stable-channel` | refused | **environment**: a `pull_request` run's `GITHUB_REF` is `refs/pull/<n>/merge`, which the branch rule `main` does not match (S6), so the job cannot run and no secret is released. No workflow in this repository uses `pull_request_target` (whose ref is the base branch) **[repo]**; adding one to `main` is T9 | environment | S6 [doc] |
| T6 | A compromised `GITHUB_TOKEN` inside the promote job | can push `stable` (`contents: write`) | `GITHUB_TOKEN` drops to `contents: read`, `actions: read`. Even with write it is not a bypass actor, so **promotion-only** refuses its push | ruleset + least privilege | S1, S4 [doc] |
| T7 | A stolen installation token (a malicious or compromised step or dependency in the job that holds it) | no such token | The token is minted last, after every check, in a job that executes no code from the tag (the `--verify-bh` build runs the tagged `bh`, so it moves to a job with no secret; see [below](#how-the-promote-job-mints-and-uses-the-token)); it is scoped to `beadhive/beadhive` and `contents: write`, masked, revoked in the action's post step, and expires after one hour at most. **Residual:** for that window the holder can move `stable` forward, not only to a commit already in the repository that descends from it but to a **new commit it writes itself** whose parent is the current tip (pushed with git, or created through the REST Git Data API), and every install of `github:beadhive/beadhive/stable#...` then builds that commit. It cannot rewind or delete `stable` (forward-only). It also has `contents: write` on every other branch, subject to that branch's rules, which is no more than any `contents: write` token has today. A signed-commits rule would not help: a commit created through the API with an App installation token is signed by GitHub and shows as verified **[recalled]**. A GitHub token cannot be scoped to one ref **[recalled]**. Detection: the bypass appears in Rule Insights (S5), and `stable` then names a commit that is not the tag's | custody + ruleset | S8, S14 [doc] |
| T8 | Theft of the App's private key | no such key | The key exists only as the `stable-channel` environment secret: not a repository or organization secret, not in sops, not in OpenTofu state, and not on the Mac after upload. GitHub gives environment secrets only to jobs that reference the environment, and only after a required reviewer approves (S6); the environment deploys from `main` only (S6). The job runs on a GitHub-hosted runner, a new VM per job (S16; self-hosted runners would void this, S6). **Residual:** private keys do not expire (S10), so a leaked key mints tokens from anywhere until it is deleted, and each token can do everything T7 describes: push a **new** commit whose parent is the current `stable` tip, which every install of `github:beadhive/beadhive/stable#...` then builds (GitHub-signed if created through the API, so a signed-commits rule does not stop it **[recalled]**); forward-only still stops a rewind or delete. Detection: Rule Insights lists every bypass (S5); response: [suspend and rotate](#rotation-revocation-and-emergency-procedures) | environment + custody | S6, S10, S16 [doc] |
| T9 | A later edit, on `main`, of `promote-stable.yml`, of `scripts/promote-stable.py`, of anything else under `.github/` or `scripts/` the promote job runs, or a new workflow that references `stable-channel` | possible for **every token with `contents: write`**: agents' tokens, personal access tokens, any workflow's `GITHUB_TOKEN` granted write, a `beadhive-automation` installation token. `main-protection` has no `update` rule and no bypass list, so it restricts *who* may push `main` not at all; it only requires signed commits and blocks force-push and deletion **[measured]** | **Honestly: no ruleset control.** `main-protection` requires signed commits and blocks force-push and deletion, but requires no pull request, so `.github/CODEOWNERS` (`* @briancripe`) enforces nothing: code-owner review is a pull-request rule, and beadhive uses no pull requests. Branch rulesets target refs, not paths, and path restrictions are push rulesets, which apply to private and internal repositories only (S2). What remains: (1) the environment's required reviewer: any job that references `stable-channel` waits for the operator, whatever its workflow file says; (2) the operator approves only a `promote-stable` run they dispatched, after reading `git log -p PREV_STABLE..main -- .github/ scripts/` (`PREV_STABLE` = the commit `stable` named before this run), which covers everything the key-holding job runs: the workflow, any action or composite action under `.github/`, and the scripts; the job is held to that surface by the normative rule that it runs only standard-library Python from `main` in isolated mode ([job shape](#how-the-promote-job-mints-and-uses-the-token), item 8); (3) a git push that changes a workflow file needs the `workflows` permission on the token **[recalled]** (the REST equivalents are documented, S13), which the stable App does not get unless [D6](#what-the-operator-decides-and-applies) grants it (what a grant widens is stated there), and which a `GITHUB_TOKEN` can never hold: `workflows` is not among the permissions a workflow can grant it (S17 [doc]). **Residual risk, accepted:** a tampered workflow that the operator approves receives the key | environment + operator review | S2, S13, S17 [doc]; (3) [recalled] |
| T10 | A repository admin or ruleset editor: disable or edit a ruleset, add a bypass actor, edit or delete the environment, replace its secret | possible | **The ruleset cannot stop this.** Creating, editing and deleting rulesets needs `Administration: write` (S4); environment settings and secrets are admin settings **[recalled]**. The controls are custody and audit: the operator is the only admin (the org has one seat, `beadhive/infra` 2026-08-12; the `maintainers` team has `maintain`, not `admin`, on `beadhive` **[repo]**); admin-capable credentials are used only from the operator's Mac (`bh-infra` writes go through the Mac); every ruleset change is in the ruleset history (S4, `GET .../rulesets/{id}/history`). Deleting the environment deletes its secrets (S7), and the environment GitHub then auto-creates has no reviewer and no key (S7), so a promotion fails closed at the gate and again at the mint. **Residual:** compromise of the operator's account defeats everything here | custody + audit | S4, S7 [doc] |
| T11 | An approval of the `stable-channel` deployment by anything other than the operator in person | possible for any session holding the operator's credentials | The environment authenticates the GitHub account, not the person. Agents never approve a `stable-channel` deployment (operator, 2026-12-17); approving through the API (`POST /repos/{owner}/{repo}/actions/runs/{run_id}/pending_deployments` **[recalled]**) is in the agents-never list below. **Open:** whether any factory or agent session holds a token of the operator's account that could approve ([D9](#what-the-operator-decides-and-applies)) | custody | [recalled] |
| T12 | A wider App: more permissions, more repositories, or a webhook | n/a | The App's permission ceiling is `contents: write` plus the implicit `metadata: read` (and `workflows: write` only if [D6](#what-the-operator-decides-and-applies) grants it, which widens T7 and T8 as D6 states), installed on `beadhive/beadhive` only; the token is narrowed again at mint time (`repositories`, `permission-contents`). Raising an installation's permissions needs an account administrator's approval (S14) | custody | S8, S14 [doc] |
| T13 | A **tag** named `stable` or `latest`, created by any token with `contents: write`, so that `github:beadhive/beadhive/stable#...` (or `latest#...`) may resolve to the tag instead of the branch | no such tag exists (`git ls-remote`, **[measured]**), but nothing stops one: no ruleset targets tags | **`channel-tag-names-reserved`**, a tag ruleset on `refs/tags/stable` and `refs/tags/latest` with `creation`, `update` and `deletion` and **no** bypass actors, so nobody, the stable App included, can create one. Which object Nix fetches for `github:<owner>/<repo>/<name>` when a branch and a tag share the name is **[unverified]**; the ruleset makes the question moot, and rehearsal step R13 checks it | ruleset | S1, S4 [doc]; the Nix resolution [unverified] |

**What this does not cover.** *What* `stable` may name: release tags have no ruleset, and any
`contents: write` token can move a tag **[measured]**: the only ruleset targets the default
branch. A forged tag must still pass the promote checks (annotated, a published GitHub release, live
on PyPI, the toolchain check), and the promote job pushes the exact commit the verify job checked.
A tag ruleset for `v*` is a separate decision, not proposed here. The one tag protection this
amendment does propose is narrower: no tag may be **named** `stable` or `latest` (T13), because
such a tag could shadow a channel branch for an installer. Nor does it protect the `latest`
branch itself, which follows every release and is outside OD4.

### The rulesets

Two repository rulesets on `refs/heads/stable`. Splitting them is what lets the stable App move
the branch forward while nothing, the App included, can rewind, delete or re-create it.

| Ruleset | Target | Rules | Bypass list |
|---|---|---|---|
| `stable-forward-only` | branch, `include: ["refs/heads/stable"]`, enforcement `active` | `creation`, `deletion`, `non_fast_forward` | **empty** |
| `stable-promotion-only` | branch, `include: ["refs/heads/stable"]`, enforcement `active` | `update` (`update_allows_fetch_and_merge: false`) | exactly one: the stable App, `actor_type: "Integration"`, `bypass_mode: "always"` |

- **Rules** (S1, S4 [doc]): `creation`, `update` and `deletion` are separate rules ("Restrict
  creations / updates / deletions": only actors with bypass permission may create, push to, or
  delete a matching ref); `non_fast_forward` ("Block force pushes") is a fourth, separate rule.
  The `update` rule's `parameters` object is optional; `update_allows_fetch_and_merge` is
  required only when `parameters` is given (S4 [doc]). Both rulesets that use `update` give it
  explicitly as `false`, so the intent is on the record rather than left to a default: the
  parameter concerns syncing a fork from its upstream, which neither `stable` nor a reserved tag
  name ever does.
- **`bypass_mode: "always"`, not the others** (S3, S4 [doc]). `pull_request` lets the actor bypass
  only through a pull request; the promotion is a direct push and beadhive uses no pull requests.
  `exempt` skips rule evaluation for the actor and writes **no** bypass audit entry, which would
  remove the Rule Insights record of every promotion.
- **`actor_id` is the App's numeric App ID** **[recalled]** (not its client ID and not the
  installation ID). The `beadhive/infra` tap ruleset uses the automation App's ID the same way
  **[repo]**. The App must be installed on the repository before it can be chosen as a bypass
  actor **[recalled]**.
- **Why not a deploy key.** A `DeployKey` bypass entry has `actor_id: null` (S4 [doc]): it grants
  bypass to every deploy key of the repository, not to one key, and deploy keys do not expire.
- **One ruleset instead of two** (all four rules in `stable-promotion-only`) is simpler, but then
  the stable App bypasses `non_fast_forward` and `deletion` too, so a stolen key or token could
  rewind or delete `stable`. Not recommended.
- **Ordering.** `stable-forward-only` blocks nothing the v0.51.0 workflow does (a non-forced
  fast-forward of an existing branch), so it can be applied as soon as it is accepted. So can
  `channel-tag-names-reserved` (below): no such tag exists, and nothing creates one.
  `stable-promotion-only` refuses the v0.51.0 workflow's `GITHUB_TOKEN` push, so it is applied
  only after `bh-vuwfsf` lands and the App, its key and its ID are in place.

`stable-forward-only.json`, ready to POST as is:

```json
{
  "name": "stable-forward-only",
  "target": "branch",
  "enforcement": "active",
  "bypass_actors": [],
  "conditions": {
    "ref_name": {
      "include": ["refs/heads/stable"],
      "exclude": []
    }
  },
  "rules": [
    { "type": "creation" },
    { "type": "deletion" },
    { "type": "non_fast_forward" }
  ]
}
```

`stable-promotion-only.json`. `actor_id` is `0` until the App exists; the command below sets it.
That GitHub refuses the POST if it is left at `0` is **[recalled]** and **[unverified]** (S4
documents only that `actor_id` is required for `Integration`), so never POST the file as is:

```json
{
  "name": "stable-promotion-only",
  "target": "branch",
  "enforcement": "active",
  "bypass_actors": [
    { "actor_id": 0, "actor_type": "Integration", "bypass_mode": "always" }
  ],
  "conditions": {
    "ref_name": {
      "include": ["refs/heads/stable"],
      "exclude": []
    }
  },
  "rules": [
    { "type": "update", "parameters": { "update_allows_fetch_and_merge": false } }
  ]
}
```

`channel-tag-names-reserved.json`, a third ruleset, on tags (T13). A tag ruleset uses the same
`creation`, `update` and `deletion` rules as a branch ruleset (S1 [doc]; `target: "tag"`, S4
[doc]). No bypass actors: no one ever needs a tag with either name.

```json
{
  "name": "channel-tag-names-reserved",
  "target": "tag",
  "enforcement": "active",
  "bypass_actors": [],
  "conditions": {
    "ref_name": {
      "include": ["refs/tags/stable", "refs/tags/latest"],
      "exclude": []
    }
  },
  "rules": [
    { "type": "creation" },
    { "type": "update", "parameters": { "update_allows_fetch_and_merge": false } },
    { "type": "deletion" }
  ]
}
```

For the operator to run, on the Mac, with a token that has `Administration: write` on
`beadhive/beadhive` (S4). **Not run by this bead; agents never run it.**

```sh
# 1. Any time after acceptance (blocks nothing the current workflow does):
gh api --method POST -H 'Accept: application/vnd.github+json' \
  -H 'X-GitHub-Api-Version: 2022-11-28' \
  repos/beadhive/beadhive/rulesets --input stable-forward-only.json
gh api --method POST -H 'Accept: application/vnd.github+json' \
  -H 'X-GitHub-Api-Version: 2022-11-28' \
  repos/beadhive/beadhive/rulesets --input channel-tag-names-reserved.json

# 2. Only after bh-vuwfsf has landed and the App, its key and its ID are on stable-channel:
APP_ID='<the stable App numeric App ID>'
jq --argjson id "$APP_ID" '.bypass_actors[0].actor_id = $id' stable-promotion-only.json \
  | gh api --method POST -H 'Accept: application/vnd.github+json' \
      -H 'X-GitHub-Api-Version: 2022-11-28' \
      repos/beadhive/beadhive/rulesets --input -

# 3. Verify: expect ["creation","deletion","non_fast_forward","update"]
gh api repos/beadhive/beadhive/rules/branches/stable --jq '[.[].type] | sort'
#    and that the tag ruleset is active (rules/branches/ does not report tag rulesets):
gh api repos/beadhive/beadhive/rulesets \
  --jq '.[] | select(.name == "channel-tag-names-reserved") | {target, enforcement}'
```

`main-protection` lives in OpenTofu in `beadhive/infra`, and a ruleset created through the API is
invisible to tofu (branches ADR, Amendment 1). The durable form is therefore three
`github_repository_ruleset` resources there, sketched below one attribute per line (HCL does not
allow more than one argument in a single-line block). It is a sketch, not a tested file: check the
attribute spelling against the provider version `beadhive/infra` pins **[recalled]**.

```hcl
resource "github_repository_ruleset" "stable_forward_only" {
  name        = "stable-forward-only"
  repository  = "beadhive"
  target      = "branch"
  enforcement = "active"

  conditions {
    ref_name {
      include = ["refs/heads/stable"]
      exclude = []
    }
  }

  rules {
    creation         = true
    deletion         = true
    non_fast_forward = true
  }
  # no bypass_actors
}

resource "github_repository_ruleset" "stable_promotion_only" {
  name        = "stable-promotion-only"
  repository  = "beadhive"
  target      = "branch"
  enforcement = "active"

  conditions {
    ref_name {
      include = ["refs/heads/stable"]
      exclude = []
    }
  }

  rules {
    update                        = true
    update_allows_fetch_and_merge = false
  }

  bypass_actors {
    actor_id    = 0 # the stable App's numeric App ID; set it before any apply
    actor_type  = "Integration"
    bypass_mode = "always"
  }
}

resource "github_repository_ruleset" "channel_tag_names_reserved" {
  name        = "channel-tag-names-reserved"
  repository  = "beadhive"
  target      = "tag"
  enforcement = "active"

  conditions {
    ref_name {
      include = ["refs/tags/stable", "refs/tags/latest"]
      exclude = []
    }
  }

  rules {
    creation                      = true
    update                        = true
    update_allows_fetch_and_merge = false
    deletion                      = true
  }
  # no bypass_actors
}
```

Whether to apply with tofu or with `gh api` is [D7](#what-the-operator-decides-and-applies). The App
ID is not a secret and may live in tofu; the key never does.

### The GitHub App

A **dedicated** App, not `beadhive-automation`. `beadhive/infra`'s App-tier rule says a new App
is justified only when the permission *ceiling* differs **[repo]**. Here the ceiling is the
same as Tier 2, but the *bypass identity* differs: a ruleset bypass names the whole App, so
`beadhive-automation`, whose key is a repository secret any branch workflow can read, would make
T4 (c) a bypass. The tier document needs a rule for that case ([D3](#what-the-operator-decides-and-applies)).

| Setting | Value |
|---|---|
| Name | `beadhive-stable-promoter` (suggestion; App names are unique across GitHub, so any `beadhive-stable-*` if taken) |
| Owner | the `beadhive` organization |
| Homepage URL | `https://github.com/beadhive/beadhive` |
| Webhook | **Active: off** (S12 [doc]); no URL, no secret, no events |
| Callback URL, user authorization during installation, device flow, setup URL | none, off, off, none |
| Repository permissions | **Contents: Read and write**; Metadata: Read-only (mandatory; GitHub adds it with any repository permission **[recalled]**); every other: No access |
| Organization and account permissions | none |
| Subscribe to events | none |
| Where can this App be installed | **Only on this account** (S12 [doc]) |
| Installation | the `beadhive` organization, **Only select repositories: `beadhive/beadhive`** |
| Private keys | one at a time, except during a rotation; held only as the `stable-channel` secret `STABLE_CHANNEL_APP_KEY` |

The permission set, as GitHub reports it on the installation:

```json
{ "contents": "write", "metadata": "read" }
```

Not `workflows` (it would let a token change `.github/workflows/` files) unless rehearsal step
R10 shows a fast-forward needs it ([D6](#what-the-operator-decides-and-applies)). Not
`administration`, `environments`, `secrets` or `actions`: the App must not be able to change the
rules or the environment that constrain it. Verify after installing, on the Mac (organization
installation endpoints need an org-admin token **[recalled]**):

```sh
gh api orgs/beadhive/installations \
  --jq '.installations[] | select(.app_slug == "beadhive-stable-promoter")
        | {repository_selection, permissions, events}'
# expect: "selected", {"contents":"write","metadata":"read"}, []
```

**Key custody.** Generate the key in the App's settings; it downloads to the Mac as a PEM file.
Store it in one place only, then delete the download:

```sh
gh secret set STABLE_CHANNEL_APP_KEY --env stable-channel --repo beadhive/beadhive < '<downloaded .pem>'
gh variable set STABLE_CHANNEL_APP_ID --env stable-channel --repo beadhive/beadhive --body '<App ID>'
rm '<downloaded .pem>'
```

No copy in sops, in OpenTofu state, in a password manager or on disk: a lost key is replaced
(rotation), never recovered ([D4](#what-the-operator-decides-and-applies)). GitHub's own guidance
calls the private key the App's most valuable secret (S10).

### How the promote job mints and uses the token

**Three ways to mint, compared.**

| Way | For | Against |
|---|---|---|
| **A. `actions/create-github-app-token` pinned by commit**, `fee1f7d63c2ff003460e3d139729b119787bc349` (v2.2.2; the pin `release.yml` already uses) | GitHub-owned and named by GitHub's docs for this (S9); scopes the token with `owner`, `repositories` and `permission-*` inputs; masks the token; revokes it in its `post` step, so it cannot outlive the job (S14) | Its JavaScript sees the key. A commit pin, not a tag, so a moved tag cannot change it |
| B. `gh api` with a hand-built JWT | No third-party code sees the key | RS256 JWT signing in shell, the key written to `$RUNNER_TEMP`, masking and the `DELETE /installation/token` revoke hand-written in an `if: always()` step: each is easy to get wrong and none is tested elsewhere here |
| C. Actions OIDC, no private key (prereleases `v3.4.0-beta` and `v3.5.0-beta` only; not in any stable release, S15 **[measured]**) | Removes the key, and with it T8 | **Not in a stable release**: it shipped only in prereleases, and the stable `v3.4.0` does not contain it (S15). The README on `main` documents a trust policy that the GitHub Docs pages above do not describe, so the GitHub-side half is **[unverified]**; its `private-key` input description requires a private App owned by the workflow repository's organization (S15). Revisit when a stable release carries it: a trust policy pinned to `environment:stable-channel` on `main` would replace this whole custody section |

**Recommendation: A**, the same pin as `release.yml`, so one pin is maintained. v3 renames `app-id`
to `client-id` and still accepts `app-id` with a private key (S15 [doc], README on `main`); moving
to v3 is a later pin bump that adds `STABLE_CHANNEL_APP_CLIENT_ID`.

**The job shape `bh-vuwfsf` implements** (normative properties; the YAML is a sketch):

1. **Split the job.** A `verify` job with no environment, no secret and `contents: read` runs
   the version, tag, PyPI, soak and toolchain checks, including `--verify-bh`, which builds and
   runs the tagged `bh`. It outputs the tag and the commit it verified, and nothing else
   crosses to `promote` (item 9). The `promote` job
   (`needs: verify`, `environment: stable-channel`) runs no code from the tag. Jobs run on fresh
   VMs (S16), so nothing the tag's code does reaches the job that holds the key. A side effect:
   the operator is asked to approve only a run whose checks passed.
2. **`GITHUB_TOKEN` stays read-only** in both jobs: `contents: read` (plus `actions: read` in
   `promote`, for the gate's reads). `actions/checkout` runs with `persist-credentials: false`, so
   `GITHUB_TOKEN` is never written to `.git/config`; the repository is public, so fetch and
   `ls-remote` need no credentials. A persisted checkout credential would also be sent on the push
   in place of the App token **[recalled]**.
3. **Fail closed before any push.** In `promote`, in order: the existing gate; then a step that
   refuses unless `secrets.STABLE_CHANNEL_APP_KEY != ''` and `vars.STABLE_CHANNEL_APP_ID` is
   numeric (an expression that yields only `true` or `false`, never the value); then
   `promote-stable.py promote --dry-run`, which re-checks the tag and the fast-forward and refuses
   unless the tag still names the commit `verify` checked. The action's own `required: true` on
   `private-key` is not a guard: the runner does not enforce required inputs **[recalled]**.
4. **Mint last**, immediately before the push:

   ```yaml
   - name: Mint the stable App token
     id: app-token
     uses: actions/create-github-app-token@fee1f7d63c2ff003460e3d139729b119787bc349 # v2.2.2
     with:
       app-id: ${{ vars.STABLE_CHANNEL_APP_ID }}
       private-key: ${{ secrets.STABLE_CHANNEL_APP_KEY }}
       owner: beadhive
       repositories: beadhive
       permission-contents: write
   ```

5. **Push with it, and only there.** The push step receives the token through `env` only
   (for example `STABLE_PUSH_TOKEN: ${{ steps.app-token.outputs.token }}`), and
   `promote-stable.py promote` gives it to that one `git push` through a credential helper that
   reads the environment variable. Never on the command line, never in a remote URL, never in
   `.git/config`, never in another step or job. The push stays non-forced.
6. **The token ends with the job:** revoked by the action's `post` step (S14), one hour at most in
   any case (S8). `skip-token-revoke` is never set.
7. **Recommended, for `bh-vuwfsf` to decide:** the gate also reads `GET
   /repos/beadhive/beadhive/rules/branches/stable` (S4) and refuses unless `creation`, `deletion`,
   `non_fast_forward` and `update` are all in force, so a promotion never runs with a ruleset
   silently gone, as it already refuses an environment silently unprotected. **If adopted, it
   changes the operator's order below:** from the moment `bh-vuwfsf` lands (step 5) every
   promotion refuses until `stable-promotion-only` is applied (step 6), so step 6 follows step 5
   immediately and promotions pause in between, failing closed. The alternative is to make only
   the `update` check depend on an environment variable that step 6 sets (for example
   `STABLE_CHANNEL_REQUIRE_PROMOTION_RULESET=1`), so promotion keeps working between the steps;
   it is weaker, because unsetting one variable then silences the check. Recommended: the pause,
   with no variable.
8. **Only standard-library Python from `main`, isolated, before the mint.** Every Python
   invocation in `promote` is `python3 -I scripts/promote-stable.py ...`, run from the run's
   `main` checkout: no other script, no `python3 -c`, no module run with `-m`, and no step that
   runs Python without `-I`. Isolated mode ignores every
   `PYTHON*` variable and does not put the script's directory on `sys.path` (S18 [doc]), so
   nothing in the checkout but the script itself is imported. The script imports only the
   standard library (true of v0.51.0 **[repo]**), and `bh-vuwfsf` adds a test that keeps it so.
   No `pip`, `uv`, Nix or other install, no code from the tag, and no action other than
   `actions/checkout` and the token action, each pinned by commit, runs in `promote`
   (`cachix/install-nix-action`, which `--verify-bh` needs, stays in `verify`). That is what
   makes the operator's review in T9 cover all of the code that runs next to the key:
   `git log -p PREV_STABLE..main -- .github/ scripts/`.
9. **The `verify` to `promote` handoff.** `promote` takes nothing from `verify` but its two job
   outputs, the tag and the commit: no `actions/cache`, no `actions/download-artifact`, no
   shared workspace or file. It reads them through `env:` only (for example
   `TAG: ${{ needs.verify.outputs.tag }}`), never through a `${{ }}` expression inside a `run:`
   script, and re-checks both before any other use: the tag must fully match the release
   pattern the script already uses, `v[0-9]+\.[0-9]+\.[0-9]+([0-9A-Za-z.+-]*)?` **[repo]**, and
   the commit must be exactly 40 lowercase hexadecimal characters (`[0-9a-f]{40}`). Either
   mismatch refuses before the mint.

If the App is missing, uninstalled or suspended, the mint fails and the job stops. If the App is
not the bypass actor, origin refuses the push. In both cases `stable` does not move.

### The `stable-channel` environment, amended

The spec in `docs/RELEASE-BUMP.md`, "The `stable-channel` environment", with the changes in bold.
`bh-vuwfsf` updates that section when it lands.

| Setting | Value |
|---|---|
| Repository | `beadhive/beadhive` |
| Environment name | `stable-channel` |
| Required reviewers | exactly one: the user `briancripe` (the operator); no team, no second user |
| Prevent self-review | off: the operator both dispatches and approves |
| Wait timer | none (the soak is measured from `published_at`) |
| Allow administrators to bypass configured protection rules | off |
| Deployment branches and tags | selected branches and tags, one rule: branch `main`; no tag rule |
| Environment variables | `STABLE_CHANNEL_OPERATOR` = `briancripe`; **`STABLE_CHANNEL_APP_ID` = the stable App's numeric App ID** |
| Environment secrets | **exactly one, `STABLE_CHANNEL_APP_KEY`: the stable App's private key (PEM). Was: none** |
| Custom deployment protection rules | none |
| The job's `GITHUB_TOKEN` | **`contents: read`, `actions: read`. Was: `contents: write`, `actions: read`** |
| Runner | GitHub-hosted (`ubuntu-latest`); never self-hosted for this job (S6, S16) |

### Rotation, revocation and emergency procedures

All of these are the operator's, from the Mac.

- **Routine key rotation** (cadence: [D5](#what-the-operator-decides-and-applies)). An App may
  hold up to 25 keys, keys do not expire, and the last key cannot be deleted before a new one
  exists (S10 [doc]). (1) Generate a new key in the App's settings. (2) `gh secret set
  STABLE_CHANNEL_APP_KEY --env stable-channel ...` from it, as above. (3) Prove it: re-promote the
  version `stable` already names, which mints a token and is a no-op for the branch (with
  `bh-vuwfsf`'s job shape; check that it still mints on a no-op). (4) Delete the old key in the
  App's settings, identified by its SHA-256 fingerprint (S10). (5) Delete the downloaded PEM.
- **Suspected leak of the key or a token.** (1) **Suspend** the installation (the organization's
  installed-App settings, or the App owner's `PUT /app/installations/{installation_id}/suspended`
  **[recalled]**): the App then cannot access the organization's resources (S11 [doc]), so no
  token minted from any key works. (2) Rotate as above, deleting the leaked key. (3) Audit:
  Rule Insights for bypasses on `stable` (S5; also the rule-suites API), `git ls-remote origin
  refs/heads/stable` against the last promotion's step summary, and the environment's deployment
  history. (4) Unsuspend. Only whoever suspended can unsuspend (S11 [doc]).
- **Revoke for good.** Uninstall the App from the organization, or delete the App. The
  promotion-only bypass then names an actor that cannot authenticate, so **nothing** can update
  `stable` until a new App is installed and the ruleset's `actor_id` changes.
- **Freeze `stable`** (stop every promotion, including approved ones): delete the environment
  secret or suspend the installation. The rulesets stay; nothing can move the branch.
- **Disable a ruleset** (lift protection), only for an out-of-band act the operator has decided,
  such as the delete-and-recreate demotion Decision 1 keeps out of band, or a ruleset that wrongly
  blocks a needed promotion: `gh api --method PUT repos/beadhive/beadhive/rulesets/<id> -f
  enforcement=disabled`, do the act, then the same with `enforcement=active` (S4, S5). Record
  each such act as an amendment here; the ruleset history keeps the change either way (S4).
  If the rulesets live in tofu, the tofu file is the change, or the next apply reverts it.

**Agents never:** register, modify, install, uninstall or suspend the App; generate, download,
read, set or delete its key or the environment secret; create, edit, disable or delete a ruleset
or add a bypass actor; dispatch `promote-stable.yml`; approve a `stable-channel` deployment, in
the UI or through the API. **Agents may:** prepare the soak evidence and this kind of record,
draft the commands, run `tests/test_promote_stable.py` and `promote-stable.py promote --dry-run`
against a scratch clone, and ask the operator.

### Rehearsal on a scratch repository

Never `origin`. A public scratch repository owned by the operator (environment secrets and
required reviewers need a public repository on the Free plan, S6), with its **own** scratch App
installed only there and its own key in the scratch environment; the production App and key are
never used outside `beadhive/beadhive`. The scratch repository gets `main` with the workflow and
script from `bh-vuwfsf`'s branch, two annotated tags, a `stable` at the older one, and an
environment configured as above. The operator runs it (it needs admin rights and an App
registration) or delegates a named step.

| Step | Do | Expect |
|---|---|---|
| R1 | Apply `stable-forward-only` only; promote with the v0.51.0 workflow (`GITHUB_TOKEN`) across a range that **includes a commit changing a file in `.github/workflows/`** | the fast-forward succeeds: forward-only blocks nothing the current workflow does. A `GITHUB_TOKEN` can never hold the `workflows` permission (S17 [doc]), so if GitHub refuses this push for that reason, the refusal is the v0.51.0 workflow's own limit, not the ruleset's: record it, because it means the current workflow could never promote across a workflow change, and it strongly suggests R10's answer for any token without `workflows`. It does not settle it: R10, with an App installation token, still decides D6 |
| R2 | As the operator (an admin, not a bypass actor), `git push --force` a rewind, then `git push --delete` `stable` | both refused (admins are bound unless listed **[recalled]**) |
| R3 | Apply `stable-promotion-only`; promote with the v0.51.0 workflow | its `GITHUB_TOKEN` push is refused: the run fails and `stable` does not move |
| R4 | A plain fast-forward push of `stable` with the operator's token, then from a workflow on a side branch with `GITHUB_TOKEN` | both refused |
| R5 | Promote with `bh-vuwfsf`'s workflow | succeeds; Rule Insights shows one bypass by the scratch App |
| R6 | Dispatch the workflow with `--ref <side branch>` | the job is refused by the deployment branch policy and never receives the secret |
| R7 | With a token minted from the scratch App, push a rewind, then a delete | both refused: the App's bypass of promotion-only does not reach forward-only |
| R8 | Remove the environment secret; dispatch | refused before any push; `stable` unchanged |
| R9 | Suspend the scratch installation; dispatch | the mint fails; `stable` unchanged. Unsuspend |
| R10 | Promote across a commit that changes a file in `.github/workflows/` | **[unverified]**: does an App token without `workflows` need it to fast-forward a branch to commits that change workflow files? The REST ref-update endpoints list `Workflows: write` (S13). If refused, see [D6](#what-the-operator-decides-and-applies) |
| R11 | Rotate the scratch key (new key, update the secret, re-promote the same version, delete the old key) | the no-op promotion mints with the new key; the old key no longer mints |
| R12 | `gh api repos/<scratch>/rules/branches/stable` | `creation`, `deletion`, `non_fast_forward`, `update` |
| R13 | Apply `channel-tag-names-reserved`. As the operator, then with a token minted from the scratch App, `git push origin <commit>:refs/tags/stable`, and the same for `latest` | all four refused. Then, with the ruleset disabled for the test only, create a tag `stable` at a commit other than the branch's and record which one `nix flake metadata github:<scratch>/stable` reports **[unverified]** today; delete the tag and re-enable the ruleset |

Then delete the scratch App and repository, or keep them for the next change to the workflow.

### What the operator decides and applies

| # | Decision | Recommendation |
|---|---|---|
| D1 | Accept, amend or reject this amendment | Accept |
| D2 | Two rulesets (forward-only with no bypass; promotion-only with the App) or one | **Two**: a stolen key or token cannot rewind or delete `stable` |
| D3 | A dedicated App (`beadhive-stable-promoter`), not `beadhive-automation`; and a rule in `beadhive/infra`'s App-tier document: "a new App is also justified when it is a ruleset bypass identity" | **Dedicated**, and add the rule |
| D4 | Key custody: the environment secret only, or also a backup copy | **The secret only**; a lost key is rotated, not restored |
| D5 | Rotation cadence | At least yearly, and at once on any suspicion; every promotion already exercises the key |
| D6 | The `workflows` permission, **only if** R10 shows a fast-forward needs it | Grant `workflows: write` to the App and mint with `permission-workflows: write` only then, and record the finding here. **What a grant widens:** every token the App mints, including one stolen from the job (T7) or minted from a leaked key (T8), can then also create, change or delete files under `.github/workflows/`, on `stable` and on every branch it can push, `main` included (`main-protection` restricts no updates, T9). It could then add or rewrite a workflow on `main`, including one that references `stable-channel`, which removes T9's control (3) and leaves only the operator's review of the diff and the environment's required reviewer (T9 controls 1 and 2); and the new commits it can push to `stable` (T7) could carry workflow changes. Forward-only still stops a rewind or delete |
| D7 | Apply the rulesets with tofu in `beadhive/infra` or with `gh api` | **tofu**, so `main-protection` and these sit together and drift is visible; the `gh api` commands above are the exact REST equivalent |
| D8 | The `verify`/`promote` job split for `bh-vuwfsf` | **Split**: the job that holds the key runs no code from the tag |
| D9 | Confirm that no factory or agent session holds a token with `Administration` on `beadhive/beadhive`, or the operator's own credentials (which could approve a deployment) | Confirm, or say what holds them; this record could not check it without reading credentials |
| D10 | Reserve the tag names `stable` and `latest` with `channel-tag-names-reserved` (no bypass) | **Reserve them**: a same-named tag could shadow a channel branch for an installer (T13), and nothing needs one |

**What the operator applies, in order, on the Mac** (`bh-infra` writes go through the Mac):

1. Accept this amendment (D1).
2. Apply `stable-forward-only` and, if D10 is accepted, `channel-tag-names-reserved` (both safe
   at once).
3. Register `beadhive-stable-promoter` as specified; install it on `beadhive/beadhive` only;
   verify the installation's permissions; generate a key; set `STABLE_CHANNEL_APP_KEY` and
   `STABLE_CHANNEL_APP_ID` on `stable-channel`; delete the PEM.
4. Run the rehearsal with `bh-vuwfsf`'s branch, and decide D6.
5. Land `bh-vuwfsf` (the workflow mints and pushes with the App token; `GITHUB_TOKEN` read-only).
6. Apply `stable-promotion-only` with the App ID, and verify the rules on `stable` (step 3 of the
   commands above).
7. Prove the whole path with a no-op re-promotion of the version `stable` already names.

Before step 5, applying step 6 would stop every promotion: the v0.51.0 workflow pushes with
`GITHUB_TOKEN`, which is not a bypass actor. Between steps 5 and 6, what happens depends on
recommendation 7 of the [job shape](#how-the-promote-job-mints-and-uses-the-token). With the
recommended gate (all four rules must be in force), every promotion refuses until step 6, so
step 6 follows step 5 immediately and promotions pause in between. Without it, or with its
`update` check behind a variable step 6 sets, the App token pushes without needing a bypass and
promotion keeps working.

**Beads.** `bh-vuwfsf` implements the job shape above, its tests, and the `docs/RELEASE-BUMP.md`
update ("The `stable-channel` environment" and "What the environment does not cover"). A new
`beadhive/infra` bead carries steps 2, 3 and 6 (the App, the secret and variable, the three
rulesets) and the App-tier rule (D3). On acceptance, Decision 1's sentence that a `stable` ruleset
is an open operator decision is superseded by this amendment.
