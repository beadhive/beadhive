# Release channels ADR — `stable` and `latest`, per-channel bd floors, the channel stamp

**Status:** **Accepted 2026-12-17** (operator, PST). The operator's answers to the eight open
decisions are recorded in [Open decisions](#open-decisions-for-the-operator) ·
**Date:** 2026-12-17 · **Bead:** `bh-4uklvq` · **Epic:** `bh-lo4cy0` (the release Rust `bh`
becomes the default install, and the Nix stable/latest channels) ·
**Amends (on acceptance):** [release-channel-branches-adr.md](release-channel-branches-adr.md),
whose "What this does not settle" left open who promotes `stable` and on what trigger, and which
had one toolchain per release ·
**Supersedes:** nothing ·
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
