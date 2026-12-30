# Changelog

All notable changes to this project are documented in this file, generated from
[Conventional Commits](https://www.conventionalcommits.org/) via
[Commitizen](https://commitizen-tools.github.io/commitizen/) (`just bump` / `just bump-preview`).
Format loosely follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/); SemVer, with
`major_version_zero = true` (breaking changes bump MINOR, not MAJOR, until `1.0.0` is chosen
deliberately — see [`docs/design/limn-naming-strategy-adr.md`](docs/design/limn-naming-strategy-adr.md#versioning-the-100--010-walkback)
for why the version was walked back from an early `1.0.0` draft to `0.1.0`).

Only `feat`/`fix`/etc. commit types land below — a `docs:`-only change (a design record, an
upgrade note) never appears here even when it matters for the release above it. When a version
needs more than its own commit list, [`docs/UPGRADING.md`](docs/UPGRADING.md) carries the
narrative note.

## v0.54.24 (2026-12-30)

### Feat

- **config**: keep the effective-config entry young from the host daemon (bh-73lptm)
- **validation**: send the predicted merge tree at submit (bh-l7z0dv)
- **release**: run chosen attest keys on the release commit before the push (bh-wzlj6i)
- **validation**: run the keys a bead merge falls back on side by side (bh-op1a3u)
- **validation**: the merge of one bead onto main may accept GitHub results (bh-op1a3u)
- **validation**: share verified remote results before the integration branch (bh-fy971z)
- **validation**: report local and GitHub result pairs for the step 2 bar

### Fix

- **config**: refresh writes once under the publish marker and a failed mark still drops entries
- **config**: keep the refresh's eligibility check in config_store (bh-73lptm)
- **config**: name the refresh marker without a leading dot (bh-73lptm)
- **config**: read the refresh's host config through the consumer port (bh-73lptm)
- **validation**: keep a sent-ahead run's id and close nothing on a send budget or a failed download
- **validation**: bound the send at submit, and give up a run that cannot be read (bh-l7z0dv)
- **validation**: keep what a stopped send-ahead had already run, and honour predispatch per entry (bh-l7z0dv)
- **validation**: check approval again after a paused wait, and keep config reads behind the port (bh-l7z0dv)
- **release**: harden the local confirm after review (bh-wzlj6i)
- **validation**: mark only the merge of a leaf bead at finish, and test the wiring (bh-op1a3u)
- **validation**: floor the trust share key at readers 0.54.24 (bh-fy971z)
- **validation**: every known remote red and unreadable history bar sharing (bh-fy971z)
- **validation**: never report the step 2 bar met without the evidence

### Refactor

- **validation**: drop a redundant source guard (bh-fy971z)

### Perf

- **validation**: list run directories with scandir for the local-red read (bh-fy971z)

## v0.54.23 (2026-12-29)

### Feat

- **release**: run rust once on the release tree after a push (bh-mv65ha)

### Fix

- **safety**: leave submodules as they are when undoing or switching (bh-mq1elp)
- **safety**: check what the snapshot's switch back writes by one rule (bh-mq1elp)
- **safety**: ask what HEAD would write, not the index (bh-mq1elp)
- **safety**: list leftovers by file and keep replaced folders (bh-mq1elp)
- **safety**: keep what an abort or cleanup would delete (bh-mq1elp)
- **safety**: do not let git write over an ignored file (bh-mq1elp)
- **hq**: keep the password off the screen in the hq advice (bh-h1gt9d)
- **hq**: close the review gaps on a refused hq read (bh-h1gt9d)
- **hq**: keep a failed hq login off the tenure cache (bh-h1gt9d)
- **hq**: leave the diagnosis of a failed snapshot to the reader
- **hq**: print the rebuild only for a store a running server cannot open
- **hq**: print recovery commands that work after a restore or prune (bh-hpe1z1)
- **hq**: keep a copy before hq restore overwrites and hq prune deletes (bh-hpe1z1)
- **release**: keep landed commits in the printed way back
- **release**: do not reset over work the release did not make (bh-b7ezr8)
- **validation**: select the rust key for the Python its parity tests read (bh-ob7h48)
- **onboard**: never advise committing credentials or delete a racing run's copy
- **onboard**: close the second review's gaps in keeping the user's files
- **onboard**: do not refuse over a server bd started during the preflight
- **onboard**: read .beads and index names whatever bytes they hold
- **onboard**: keep what the review found onboarding could still lose
- **onboard**: keep every file that could be saved still saveable
- **onboard**: never delete or empty files the user already had
- **release**: run the rust key outside the venv by hand too (bh-mv65ha)
- **release**: make the rust run restartable and answerable (bh-mv65ha)

### Perf

- **work**: import the bd routes on demand and kill an abandoned early read (bh-lx768n)
- **work**: load less for work show and read its gates alongside (bh-1a2rcn)

## v0.54.22 (2026-12-29)

### Feat

- **setup**: say what to do when bd 1.4.x meets a store that was not upgraded (bh-63drij)

### Fix

- **tests**: accept store_upgrade in the hive ready JSON stand-in (bh-5ze604)
- **setup**: make the bd store upgrade guide safe to follow (bh-63drij)
- **tests**: compare bh hq bd with the commands bd 1.3.4 has (bh-2gk5yt)

### Perf

- **cli**: load only what config get and hive status need (bh-jll5jw)

## v0.54.21 (2026-12-28)

### Fix

- **hq**: refuse sql comments outside quotes in bh hq bd (bh-mmmplz)
- **hq**: pin bd routing for bh hq bd and close review gaps (bh-mmmplz)
- **hq**: check this frame's standing before an HQ write (bh-mmmplz)
- **hq**: keep bh hq bd on the HQ store (bh-mmmplz)
- **contrib**: publish from a never-pushed state remote on bd 1.3.4 (bh-e4cwg2)
- **tests**: let the concurrent journal writers finish on a loaded host (bh-7xb0dr)

### Refactor

- **cli**: keep only the hive list tree from the read-command change

### Perf

- **native**: answer work ready on a verified entry hit (bh-nimaua)
- **cli**: load less for work ready, work show and hive list, and ask git once

## v0.54.20 (2026-12-28)

### Feat

- **contrib**: send the approved issue to GitHub, at most once (bh-09jscw)
- **contrib**: publish opens the approval for the exact content and stops (bh-09jscw)
- **contrib**: compute what a publication sends and its digest (bh-09jscw)
- **config**: publish fleet config on a route=api host
- **hq**: publish and recover fleet config over /config/{plan,apply}

### Fix

- **contrib**: correct two sentences about sharing a send (bh-09jscw)
- **contrib**: never suggest a code push, honour pull-only, allow joiners (bh-09jscw)
- **contrib**: use intake's public leak check and classify the push (bh-09jscw)
- **contrib**: publish pushes bead state only where the hive already does (bh-09jscw)
- **contrib**: close the review's gaps in publish (bh-09jscw)
- **guard**: refuse a GitHub push behind unknown flags and in `bh hq bd` (bh-iumi37)
- **guard**: gate only GitHub in the passthrough tracker refusal (bh-iumi37)
- **guard**: send nothing to an upstream tracker through the bd passthrough (bh-iumi37)
- **test**: pin the top-level help with the new escalate summary
- **escalate**: keep exit 1 without an HQ and make the report command safe to paste
- **escalate**: without an HQ, don't ask anyone to create one
- **hq**: a rerun on a provisioned host is not an address conflict
- **hq**: redact HQ addresses and refuse ones that cannot be the HQ here
- **hq**: refuse hq clone and host provision without a stated HQ address
- **test**: serve the stale gate through the gate read submit decides on
- **work**: accept only the review reasons submit writes
- **work**: name the configured command in the lookalike refusal
- **work**: explain a gate that only reads like a review gate
- **work**: only a real review gate counts as a review
- **hq**: say only what was read, and learn nothing looser on the api route
- **hq**: refuse a fleet publication that loosens trust on the api route
- **hq**: report api publication refusals and unchanged snapshots truthfully
- **hq**: keep fleet.yaml layout when the mode or profile verbs rewrite it

## v0.54.19 (2026-12-28)

### Fix

- **hq**: count an HQ that is or was on this machine as configured
- **doctor**: keep the trust profile section once a profile was learned from an HQ
- **hq**: say "none is needed" only when nothing configures an HQ
- **setup**: take the HQ off the setup guide's main path
- **hive**: treat a missing HQ as information, not a warning or failure
- **hq**: keep `bh hq init` local unless a remote is asked for

## v0.54.18 (2026-12-27)

### Fix

- **cli**: load state with intake before the first write
- **cli**: load intake before the first write when it is on
- **contrib**: accept only an exact approval for an upstream push (bh-zy6drl)
- **contrib**: count only an approved publication gate before an upstream push (bh-zy6drl)
- **work**: offer no gate resolve for a gate that mentions security
- **work**: close the leftover gaps around open gates at landing
- **beads-client**: keep waking due defers when a session opens
- **work**: name the status when a refused claim leaves the bead unheld
- **work**: do not report a deferred bead as claimed
- **hive**: keep and name a record that could still go without a word

### Perf

- **cli**: load neither intake nor Herdr when a bh work command starts
- **beads-client**: open a bead session without computing all ready work
- **plan**: read every molecule in one query instead of one bd lookup per swarm (bh-p09pbu)

## v0.54.17 (2026-12-27)

### Feat

- **hive**: add --discard to archive prune, in wire release 2.49.0

### Fix

- **tests**: pass the store env at bd init, and widen the stateful probe
- **hive**: a server that ended since it was listed is not could-not-tell
- **hive**: leave another user's unread Dolt server out, and read what one holds open
- **hive**: a Dolt server is the clone's own only if all it uses is inside
- **hive**: assess a clone without starting a Dolt server, and stop its own
- **work**: refuse to land an epic while a gate that names it is open (bh-6strrt)
- **work**: raise for an absent bd from the gate reads under strict reads (bh-ya4lu5)
- **work**: refuse a land or claim when the gates cannot be read (bh-ya4lu5)
- **tests**: spawn under the shared guard in every unit test (bh-1r2cmr)
- **tests**: read the file system type on Linux only in the worktree-root test (bh-1r2cmr)
- **hive**: close the prune review findings on stores, remotes and worktrees
- **hive**: annotated tags no longer keep an archive; name what goes unasked
- **hive**: prune only holds what exists nowhere else
- **safety**: count commits only a tag, note or other ref reaches
- **hive**: archive prune keeps archived clones that hold unique work

### Refactor

- **hive**: move the offline Dolt store check into adapters

## v0.54.16 (2026-12-27)

### Feat

- **flake**: move the latest channel to bd 1.4.2
- **native**: answer work issue, brief and list on an HQ host (bh-unho8s)
- **native**: admit the audited config sections on an HQ host entry
- **native**: answer bh bd lookups from the verified entry on an HQ host
- **native**: answer from the shared config entry on the SQL route

### Fix

- **tests**: isolate the SQL adapter registration in the HQ port tests (bh-jis9m9)
- **plugins**: give outside_code a public surface (bh-f5v5o4)
- **cli**: unfreeze at exit when an outside plugin was loaded (bh-f5v5o4)
- **work**: let only a listed wisp hide an issues gate of the same id (bh-s0g8rw)
- **retire**: name every held record found right before a purge (bh-qw1sgq)
- **worktree**: hold the records that were still read as empty (bh-qw1sgq)
- **worktree**: --discard gives up only a record a check named (bh-qw1sgq)
- **retire**: look at each worktree once before a purge deletes the clone (bh-qw1sgq)
- **worktree**: name a deleted worktree's work when a clone is archived (bh-qw1sgq)
- **tests**: keep remembered config validation out of unrelated tests (bh-ggqwql)
- **config**: pin the package folder before reusing a validation pass (bh-kynhns)
- **config**: never record a validation pass for replaced or warning code (bh-kynhns)
- **native**: answer a closed stream natively and read a hive checkout without GIT_* (bh-unho8s)
- **native**: delegate a lookup whose folder is in doubt (bh-unho8s)
- **native**: leave a hive kind the ports do not name to Python
- **native**: skip a failed-push line without a store key, as Python does
- **config**: skip a future-dated read when a service picks its entry file
- **config**: keep a service's HQ read apart from the shared config entry
- **native**: tighten the passthrough tests and listed differences
- **native**: delegate on the push log only when Python would report it (bh-hoxky7.3)
- **native**: pass BD_DOLT_AUTO_PUSH=false to every native bd (bh-qai376)
- **native**: let BH_DURABLE_CACHE_DIR through the native allow-list (bh-7l8l28)

### Refactor

- **native**: share the hive kind helper from the ops table module (bh-unho8s)

### Perf

- **cli**: keep the collector off while bh loads, then freeze (bh-f5v5o4)
- **work**: find one bead's gates by a query instead of listing every gate (bh-s0g8rw)
- **config**: walk the loaded modules as strings (bh-kynhns)
- **config**: remember which config bytes passed validation (bh-kynhns)

## v0.54.15 (2026-12-26)

### Fix

- **arch**: keep component label answers when flat groups exist
- **tests**: read EINVAL from pidfd_open as gone unless the process lives (bh-o4hf12)
- **worktree**: never read a held record that changed as an empty one (bh-foutnw)
- **build**: clear only the build's own worktree record (bh-foutnw)
- **worktree**: drop a gone record by its own directory, never by path (bh-foutnw)
- **worktree**: see staged work in a submodule store with no checkout (bh-foutnw)
- **worktree**: keep the record of a missing worktree that holds work (bh-foutnw)
- **worktree**: name every file before a landing offers --discard (bh-wdb4f6)
- **worktree**: keep what only a submodule holds (bh-wdb4f6)
- **worktree**: print update-index commands that work, and hold a write for a lost exec bit (bh-wdb4f6)
- **worktree**: say how to go on from a hidden edit, and heed core.fileMode (bh-0vrrr3)
- **worktree**: keep a worktree with edits that git status does not show (bh-0vrrr3)
- **validation**: read a run manifest again after a failed read
- **validation**: keep the run index from answering with an older run
- **work**: hold what a stopped rebase or merge keeps out of sight
- **work**: keep a worktree whose commits nothing else reaches
- **work**: say the right way on from a rejection, and list gates once (bh-dglmiz)
- **work**: a rejection wins over an approval made at the same moment (bh-dglmiz)
- **validation**: skip a uv reclaim only while there is room to spare

### Perf

- **validation**: scan the run history once on a verdict miss
- **validation**: rate-limit the uv cache reclaim by last clean

## v0.54.14 (2026-12-26)

### Feat

- **wire**: add --discard to the four removal verbs in wire release 2.48.0
- **work**: add claim --refresh to force a state pull, in wire release 2.48.0

### Fix

- **retire**: refuse before anything is written, and let --discard answer for files only
- **retire**: leave files bh and bd write again out of the --purge check
- **worktree**: say what a refusal and a discard really cover
- **work**: validate a batch claim before --refresh pulls, and say when there is no remote
- **worktree**: refuse to delete files found nowhere else unless --discard
- **worktree**: keep a worktree when its dirty state cannot be read
- **work**: pull after a reboot or when the tracking ref is ahead of main
- **work**: keep the pull record ahead of every push, and bound the claim's HQ read
- **worktree**: close the gaps found in review of the ignored-file scan
- **worktree**: keep worktrees holding ignored files found nowhere else
- **worktree**: keep commits that did not land when pruning
- **work**: see changes that git config hides before removing a worktree
- **work**: keep uncommitted files when an epic lands

### Perf

- **beads**: open one bead-server session per command (bh-yhopnq)
- **work**: skip the claim's state pull when nothing new can be on the remote

## v0.54.13 (2026-12-25)

### Fix

- **work**: keep uncommitted edits when a bead merge conflicts

## v0.54.12 (2026-12-25)

### Fix

- **work**: refuse a bead merge when the branch moved after approval
- **work**: close a landed merge only on a green verdict for the landed code
- **hq**: report the beadyard from the api snapshot on an api host
- **hq-storage-dolt**: stop a Dolt test server that fails to become ready
- **validation**: run the raw-bd boundary test at check
- **native**: upgrade a store entry by name in the version-mismatch repair
- **install**: upgrade a flake install by entry name, not by adding again
- **tests**: keep the daemon process and its environment checked across the outage stage
- **tests**: split the live daemon scenario into three watched stages
- **hq-storage-dolt**: hold the contract server's port until Dolt listens
- **release**: go red with the cause when the Homebrew formula misses a release
- **validation**: take turns creating the run-store index schema
- **tests**: plan the template-churn setups in a fresh interpreter
- **tests**: reserve a test server's port until its server runs
- **ci**: wait per leg for the PyPI index uv reads, and report each leg's latest attempt

## v0.54.11 (2026-12-23)

### Feat

- **setup**: warn on unsupported bd and dolt versions and document the three sources

### Fix

- **tests**: collect live-contract nodes in a fresh interpreter

## v0.54.10 (2026-12-23)

### Feat

- **frame-bridge**: report readiness by sd_notify and take a call deadline

### Fix

- **tests**: recover the live Frame Bridge reconnect when a resnapshot is legal
- **operator**: keep cancellation when a drained feed call fails
- **tests**: make the live daemon contract rendezvous deterministic (bh-zvpc8)
- **native**: do not forward a typed Ctrl-C twice on macOS (bh-j2ijn1)
- **work**: cancel every expired seat before telling its siblings

## v0.54.9 (2026-12-23)

### Feat

- **native**: read the schema-2 effective-config entry and answer from a verified hit
- **config**: write a schema-2 shared effective-config entry for native readers
- **tests**: Dolt testcontainers store backend for unfenced runs (bh-ry0i0n)

### Fix

- **tests**: allow BdHive._init_store in raw-bd boundary allowlist (bh-8vg7uh.3)
- **native**: delegate before the port when the payload's exit words are unknown
- **native**: write --version as a buffered print, word write errors by errno, delegate a git that cannot start
- **native**: write answers as the payload's streams do and decide delegations before bd runs
- **native**: delegate work brief on an entry hit before any process starts
- **native**: run no bd before a delegation on an entry hit
- **native**: delegate a two-stream bd forward and stop at a failed banner on a hit
- **native**: write the authority banner before a verified hit's answer
- **native**: delegate config get on a string holding an escape
- **native**: hold a verified entry's payload to the strict subset
- **config**: refuse native reads under case variants of the names Env matches
- **config**: refuse native reads under legacy WS_* aliases; count every startup nudge
- **config**: record startup nudges only for a full CLI writer; name the HOST file in the entry
- **tests**: give every container store its own database, not its prefix's (bh-nivsty)
- **tests**: contain bd serve and its proxy to the test run that started it (bh-pi6b33)
- **config**: refuse fence mechanism names that break the name rule (bh-8xlylb)

### Perf

- **validation**: check-subset recipes for the packages, bd-cli and hq-storage keys

## v0.54.8 (2026-12-23)

## v0.54.7 (2026-12-23)

### Feat

- **wire**: publish wire release 2.47.0 with bh host quiesce on, off and status
- **host**: bh host quiesce on|off|status, a quiet mode check, submit, merge, finish and attest refuse under
- **work**: probe every active epic container with merge-tree after a landing on main
- **work**: memory-aware claim and assign admission
- **controller**: integration-repair ratio and kickoff-to-landed time per molecule

### Fix

- **validation**: open_overlap cache honours ADR A1.9 and the bh-cdppxv review nits
- **tests**: drop the data-read anchor allowlist entries for the declared contracts
- **tests**: declare the checkout reads of tests/contracts for the data-read guard
- **validation**: the stateful probe never passes silently

## v0.54.6 (2026-12-22)

### Feat

- **validation**: record a red refused under fail and match shadow reds by run
- **validation**: on_remote_red fail decides a remote red and fails the gate at once
- **config**: on_remote_red and on_remote_red_keys on a trust entry, with their reader floor
- **work**: refresh-bubble trailer and tree audit; refresh verb tier messages
- **worktree**: regenerate tier and retired-path rule in the container refresh
- **config**: per-hive work.conflict.regenerate entries with a reader floor
- **install**: advise stage/switch/confirm on a host adopted onto the release pointer

### Fix

- **config**: warn about the global work.conflict.regenerate only when non-empty
- **worktree**: tier index, HEAD, literal staging and bubble-audit guards
- **tests**: declare the checkout reads of the sccache-pin and rust-check-subset tests
- **validation**: floor work.gate.check_subset for fleet readers
- **docs**: wrap long lines in the artifact inventory spike

### Refactor

- **validation**: stop reading and guarding three generated design artifacts

### Perf

- **validation**: run a check-phase subset of a key routed remotely at submit
- **tests**: cut native replay to 38 s and config write parity to 17 s

## v0.54.5 (2026-12-22)

### Feat

- **validation**: rust legs restore the seed only after verifying its signed manifest, else run cold
- **config**: seed_identity is the seed workflow's identity on refs/heads/main
- **validation**: validate_runner content-digest and full cache digests for the seed manifest

### Fix

- **tests**: declare the checkout read of the spawned leg-seed CLI in the data-read guard
- **validation**: floor work.gate.stateful_probe for fleet readers

### Perf

- **validation**: run impact-selected stateful tests at check/submit

## v0.54.4 (2026-12-22)

### Feat

- **doctor**: run-record index drift section, rebuild command and docs for the store port

### Fix

- **tests**: declare the release.py read in test_recover_apply_ends_the_lane
- **validation**: verify the validator digest over the run's attested path set
- **tests**: keep Hypothesis source mining out of the run-store index property test
- **tests**: classify a sqlite file: URI by the path it names in the data-read guard
- **validation**: store run-index identity as text so 64-bit inodes cannot overflow
- **release**: let B's own gates through the release lane; the keeper only adopts its marker

### Refactor

- **validation**: put the run-record store behind a port with a filesystem adapter

### Perf

- **validation**: opt-in SQLite index adapter for the run-record store
- **release**: hold this frame's other remote dispatches while a release is in flight

## v0.54.3 (2026-12-21)

### Fix

- **tests**: exempt uv's cache lock probe in the private-path policy
- **release**: derive the prepare wait from queue_timeout + timeout
- **validation**: keep a left run when a re-observe poll or fetch fails
- **validation**: give a run started under the default title a bounded title grace
- **frame-bridge**: deliver a demo invalidation on the daemon event alone
- **isolation**: reap the fence's namespace pid 1 before the front door returns
- **validation**: skip a uv cache a running uv holds instead of waiting on it

### Refactor

- **config**: turn the config dependency ledger into a one-way ratchet

### Perf

- **release**: carry docs through a bump whose changelog only gained its section
- **ci**: restore a main-built git in validate-setup instead of building it
- **rust**: bump sccache pin to 0.22.0 and key manifest-dir env deps per checkout

## v0.54.2 (2026-12-21)

### Feat

- **hq**: operator-bound hq.api calls present an opt-in operator client cert

### Fix

- **doctor**: isolate the bd schema scratch probe from shared-server env/config
- **test**: doctor tests are hermetic against a checkout local .mcp.json
- **test**: local integration key watchdog uses the full-gate bound
- **release**: recover measures a non-commit remote ref as unable to carry the bump
- **nix**: installed beadhive files are the wheel's; release-measurement parity check
- **nix**: bundle env includes release-verify; error names the Nix and uv remedies
- **hq**: rebind notices and operator hints name the operator client cert
- **release**: re-observe a release-exact run left queued by its run id
- **validation**: wait out a queued gh-actions run on a wall-clock budget

## v0.54.1 (2026-12-20)

> 0.54.1 was never published; its changes ship in 0.54.2.

### Fix

- **release**: the bump preflight may stand on the release push proof of B (opt-in host key)

### Perf

- **release**: read B's release proofs once per scan and time the push tail

## v0.54.0 (2026-12-20)

### Feat

- **validation**: plan leg-split keys into parallel legs and one combine entry
- **doctor**: warn when a hive or HQ store remote is behind local by commits or age
- **sync**: the host daemon publishes HQ Beads state on a timer (hq.sync)

### Fix

- **test**: gate the replica-kept expectations on the measured bd version
- **fence-orphan**: recognise bd 1.3.4's pull merge as bd's own on a replica
- **release**: bound the overlap's git reads without the stdlib's sleep-polling reap
- **fence-orphan**: route synthesized pull argv through a named program constant
- **sync**: the hq.sync timer honours HQ's writer fence
- **config**: classify hq.sync as host-local, floor its keys, own the .beads exceptions
- **doctor**: own remote_behind in the root module manifest
- **beads**: a replica keeps bd's post-pull is_blocked recompute instead of refusing
- **beads**: a fenced replica levels with the remote instead of merging on pull
- **beads**: run the real-store floor test in the core test-bd-next scope
- **beads**: v74 refusal names bd 1.4.0, real-store test runs in the bd lane, bd-test pin drift-checked

## v0.53.2 (2026-12-20)

### Fix

- **validation**: link verify checkouts from a durable uv cache on their own filesystem
- **host**: admit and hive lease adoption judge the running release, not the registration's
- **host**: emergency admission accepts a SQL frame live by its session row

### Perf

- **release**: run B's local-only release keys while waiting for its remote run

## v0.53.1 (2026-12-20)

### Fix

- **host**: emergency admission checks the running release and names the SQL opt-in on api
- **hive**: bh hive ready fails a Dolt remote that differs from HQ's descriptor
- **heartbeat**: hives-ready reads frame caps through the HQ control plane
- **ci**: capture the PyPI index page before grepping; distinguish unreachable from absent
- **ci**: install-matrix resolve waits for the PyPI simple index before legs start

## v0.53.0 (2026-12-19)

### Fix

- **test**: gate the bh-clqa5 skip repro to bd < 1.4.0 and pin bd 1.4.0's fix (bh-qw7ks6)
- **test**: declare the spawned channel-toolchain script read as ** (bh-or9z8t.5)
- **test**: hold the devshell flake probe and the replica refusal contract to the two toolchains

## v0.52.0 (2026-12-18)

### Feat

- **nix**: stable and latest flake bundles with bh-native, stamped, verified per bundle
- **install**: read the release_channel build stamp in bh --version --json and doctor
- **beads-client**: raise the client bd floor to 1.3.4 in Python and Rust

### Fix

- **host**: stage resolves uv as BH_UV, PATH at the pin, the pinned copy, then a download
- **work**: keep a merged bead open instead of force-closing past an open blocker
- **native**: name the Nix repair for a version mismatch in a store environment

## v0.51.0 (2026-12-17)

### Feat

- **nix**: flake packages.bh-native, the Rust bh repacked into the platform wheel in the uv2nix venv
- **release**: operator-gated, soaked stable promotion and per-channel bd floors
- **bd**: raise the global bd floor from 1.3.0 to 1.3.4
- **validation**: release gates take the broker's critical-path class so they are admitted ahead of queued heavy work
- **validation**: configurable post-dispatch run lookup budget on the gh-actions routing entry

### Fix

- **validation**: pass the process env to the key-group priority class so BH_VALIDATION_RELEASE lifts finish, attest and push-main gates
- **validation**: bind each collect document to its partition job by artifact id
- **validation**: format precheck registration test
- **validation**: run the PACKAGE_TESTS registration check in the always-on precheck

## v0.50.0 (2026-12-17)

### Feat

- **native**: ship the pinned uv download in release archives
- **install**: cargo binstall metadata for the cargo-dist release archives
- **fence**: guard the four bd 1.4 schema v74 versioned tables where present
- **native**: answer bd json reads over the Beads API when the hive routes to it
- **rust**: bd-api-v0-client session layer: negotiation, capabilities, auth and endpoint discovery
- **beads**: serve the api-ready shell writes over the held Beads session through the operation matrix
- **rust**: add crates/bd-api-v0-client generated by progenitor from the pinned /v0 spec, with a drift check
- **work**: route lease heartbeat and reclaim over the API when the server has the capability
- **beads**: capability-gated matrix rows and session methods for the 1.4.0 operations
- **beads-client**: pin the bd 1.4.0 /v0 spec and regenerate the client as bd_api_v0_client
- **release**: the release push reads B's release-exact proof under step 2 (RX.6)
- **validation**: release_push, step 2's own trust switch for the release push (RX.6)
- **validation**: release-exact shadow bar, doctor note and runbook
- **release**: release-exact remote attest and the bump preflight's release-exact read
- **validation**: add the release-exact column and its trust-seam cell (R1-R3)

### Fix

- **build**: guard the uv-download rust leaves on the beadhive crate; INSTALL.md prose agrees on --force
- **tests**: pin intake report store kit case count at 40
- **tests**: hq backup round trip runs in the store-owning env; CLI route subset lists _remove_labels with a clear_state contract case
- **tests**: register validation recipe signals tests for the broker package
- **validation**: re-read a not-found post-dispatch run within the lookup budget
- **tests**: cover test_bd_read_wake_int in beadhive-beads-client PACKAGE_TESTS
- **fence**: bh hive fence repair re-installs the write guard on the writer of a cut-over hive
- **tests**: the session-reads store fixture drops the sandbox shared-server variables for product bd calls
- **tests**: every bd call after init in the real_service tests uses the store-owning env
- **tests**: declare the guard's repo read and format the helper edits
- **tests**: store-creating bd init --server helpers pass a store-owning env, with a guard test
- **hive**: refuse migrate-storage by name on bd >= 1.4.0
- **validation**: register the container's lease and session-write tests as root dependents
- **bd-api-v0-client**: parse the endpoint URL, never follow redirects, keep reads and writes off the CLI fallback
- **bd-api-v0-client**: keep progenitor's 15s connect and request timeouts, and test the jiff timestamp decode
- **release**: accept every inheriting workspace member moving in a version-only Cargo.lock bump
- **dispatch-state**: send the CLI default grace on the lease reclaim API path
- **work**: keep the lease API seam in the dispatch-state module
- **validation**: forward SIGTERM/SIGINT to recipe process groups and reap them
- **test**: name the call stack that reaches the real clock in the step-2 wait guard
- **release**: bound the catalog drift check without the stdlib's sleep-polling reap
- **test**: scope the no-real-clock guard to the waiting thread
- **release**: run the release-push remote-run wait on an injected time provider
- **validation**: refuse release-exact in accept_at without submit (RX decision 5)

### Refactor

- **native**: fold the generated bd_api_v0 client into crates/beadhive

### Perf

- **work**: serve states_for from one batchGet when the bound session has issues.batchGet
- **validation**: collect a sharded key's selection beside its shards; check the partition in a data-only job

## v0.49.8 (2026-12-16)

### Fix

- **tests**: the non-pytest drift test declares reads_repo for its just spawn
- **validation**: a declared non-pytest key (docs, rust, demos, unit, architecture-contracts) yields a verdict without JUnit counts
- **tests**: a timed-out or aborted gate run kills its whole process tree, and worker daemons stop at worker exit
- **validation**: document the local engine's queue view in the broker package
- **validation**: a key waiting for a local broker grant says so in the gate output, doctor and a queue view
- **validation**: the local broker engine answers a read-only queue snapshot and can publish it

## v0.49.7 (2026-12-16)

### Fix

- **host**: on a frame with no current, adopt stages the running version, then checks its seal and measured digest
- **runtime**: admit a frame's first pointer from a verified seal and accept --rollout
- **host**: refuse adopt and warn in doctor on a later systemd drop-in override or a vendor unit
- **tests**: declare the repo-script spawn in the apt drop-script test
- **ci**: drop the Microsoft apt source before every apt-get update
- **tests**: wait on the daemon ready listener
- **tests**: live-contract asserts snapshot status and waits on daemon readiness
- **doctor**: share the writer-fence probe with warnings and run every section by default

### Perf

- **doctor**: fan out the writer_fence section over read-only bd reads

## v0.49.6 (2026-12-16)

### Fix

- **validation**: re-read a just-dispatched run and name the observed fields on refusal
- **validation**: never-observed route entries stop filling gh-actions capacity
- **host**: adopt drives a system daemon unit through a root drop-in

## v0.49.5 (2026-12-16)

### Fix

- **tests**: wait for the stray child's ready handshake before scanning in test_cluster_rewind_pool

## v0.49.4 (2026-12-15)

### Feat

- **validation**: finish-exact shadow bar S1-S8, F5 doctor note and operator runbooks
- **work**: exact-tree finish — build M, dispatch, compare-and-swap land, skip postland
- **validation**: router evidence keys, finish-exact shadow suppression, candidate threading
- **validation**: trust seam for finish-exact (F1/F2/F5, shadow evaluation, ledger M/P/C)
- **validation**: finish-exact column, landing_boundary candidate rows, shadow_at config field
- **doctor**: skip warnings and writer_fence by default; add --section and --full

### Fix

- **wire**: move PLUGIN_WIRE_RELEASE and conformance fixtures to wire 2.46.0
- **tests**: give each finish-exact merge its own commit date
- **validation**: merge main so a finish-exact gate shards by recipe and holds identity first
- **tests**: stop the role-apply cwd leak and guard against cwd leaks
- **validation**: merge main so a finish-exact gate holds identity through hold_identity
- **validation**: count only verified finishes in S2 and keep every boundary's report
- **doctor**: keep the bd schema refresh on plain doctor and point hints at the skipped sections
- **wire**: approve doctor --section and --full as appended optional parameters

## v0.49.3 (2026-12-15)

### Feat

- **validation**: a remote gate placement takes the identity lock but no host slot

### Fix

- **validation**: report an unshardable routing entry in config validate and doctor
- **validation**: routing shardability from the candidate's expanded recipe chain
- **validation**: take identity before host slot on every gate path
- **validation**: keep a failing shard's exit status when its JUnit upload is lost
- **isolation**: hide /run, container sockets and the terminal from local fences
- **ci**: bind each fenced verdict artifact to the job that produced it
- **release-smoke**: honour UV_PYTHON when picking the interpreter
- **tests**: quiet git settings in the test_work and test_host_lease_cli template fixtures
- **tests**: thread the injected cpu_count through the broker engine end to end
- **validation**: run the release smoke from the lock so a cold fenced runner passes
- **validation**: run release-smoke offline so root-composition passes inside the fence

### Refactor

- **validation**: extract a typed validation-admission port over the flock host slots

## v0.49.2 (2026-12-15)

### Fix

- **validation**: keep the legacy sweep exact so shadow refs are never swept
- **ci**: retry a failed validate artifact upload up to 3 times and report a persistent failure as infra
- **tests**: wait on a readiness line from the g21 host sentinel before scanning /proc
- **validation**: the validator, not the candidate tree, writes the fence proof
- **tests**: quiet git in the release-flow fixture and ignore stale maintenance locks at capture
- **validation**: prune shadow validate refs by parsing the shadow/ tail
- **tests**: disable git auto-gc and auto-maintenance in every test fixture repo
- **tests**: bound frame-bridge live setup steps by the shared test budget
- **beads-client**: harden the RemoteEndpoint session to match the Rust client

## v0.49.1 (2026-12-14)

### Feat

- **beads**: report a wedged push lock in doctor and hive ready
- **validation**: add work.validation_remote.ref_base (default refs/heads/bh/validate/) and root every validate ref, trigger and prune at it
- **native**: route bh --hive/-a bd reads to the named or every hive
- **validation**: carry the fence proof into v2 shard verdicts and the aggregate
- **validation**: point the key run's fenced legs at DIR/fence-proof.json
- **isolation**: run the four fence checks inside each key run and write fence-proof.json
- **validation**: carry the advisory lane's prune and timeout settings into routed entries

### Fix

- **state_push**: name watched push processes so the bd boundary scan ignores them
- **beads**: key push-lock re-entry by file identity in the canonical module
- **native**: allow BH_DEV, BH_BD_PASS_ENABLED and BH_DEBUG through the native allow-list (bh-8snmro)
- **test**: declare the justfile read and run just in a scratch copy for the unfenced-set test
- **ci**: pass --backend in validate-dispatch verdict steps and keep gate and shadow runs apart
- **work**: return at once from close --await-sync in a forwarded checkout
- **guard**: share one store-publish matcher between the guard and the bd passthrough
- **hub**: force bd auto-push off in the bounded aggregate bd call
- **tests**: wait for the reaped child via pidfd instead of a sleep poll
- **tests**: reap the bwrap-wrapped stand-in child by pid in the supervised-child test
- **ci**: disable the microsoft apt source before apt-get update in validate-setup
- **beads-client**: refuse userinfo in RemoteEndpoint URLs, closing the loopback-prefix bypass

## v0.49.0 (2026-12-14)

### Feat

- **validation**: refuse to start a run when free disk is below a configurable floor
- **doctor**: report the routing table, inert notes and shadow agreement
- **validation**: route keys in selective_validation behind enabled, with shadows and the exit-75 split
- **validation**: attested store, the trust edge and the boundary read filter
- **validation**: the configured trust policy with run binding and RemoteResult.corr
- **validation**: the verifier port and the keyless adapter with config pins
- **validation**: offline Sigstore bundle verification and the keyless pin policy
- **validation**: route ledger, capacity, orphan handling, circuit breaker and producer cross-check
- **validation**: the pure router — route, static_problems and aggregate_key
- **validation**: validate-dispatch workflow, dispatch client and shape tests
- **validation**: phase-2 attestation writer and dispatch-plan check
- **config**: add work.validation_routing and work.validation_trust sections
- **validation**: gh-actions cancel, ingest by backend name, v2 verdicts from the runner
- **validation**: RemoteBackend.cancel on the port, the fake and the contract kit
- **validation**: the validator path set and validator_digest(commit)
- **validation**: landing_boundary and the trust seam protocol with AdvisoryOnly
- **validation**: remote-verdict-v2 and remote-attestation-v1 schemas
- **beads**: the hive.sync loop as the single pusher per store, behind hive.sync.single_pusher
- **doctor**: surface unpublished bead state in doctor, hive ready and a one-line banner
- **work**: kick off the advisory lane after submit and show its results in work show and at finish
- **scripts**: state the fallback reader's scope, time span and catalog-only share
- **native**: switch the fallback counter by a per-home marker and never open a non-regular log
- **scripts**: report the native fallback invocation share
- **native**: count native vs delegated bh invocations when opted in
- **native**: own hive.context in the ownership table
- **native**: port bh hive context to Rust
- **native**: own worktree.path in the ownership table
- **native**: answer bh worktree path in the shim
- **native**: own config.set and config.unset in the native table
- **native**: port bh config set/unset at host level over yaml-edit
- **native**: answer bh --version and -V from the lockstep package version
- **native**: make bd native-owned
- **native**: bh bd show/comments/list/search through a read-verb allow-list
- **native**: make work.issue, work.list, work.ready and work.brief native-owned
- **native**: answer bh work issue/list/ready/brief in the shim
- **native**: make config.get native-owned
- **native**: native dispatch, the M3 overlay, the config loader and config get

### Fix

- **validation**: register tests/test_engine.py as a beads-client root dependent
- **validation**: keep the broker lease lookup on the routed path so selective validation names no workspace package
- **test**: treat dead-state and mid-probe-reaped processes as dead in pid_alive
- **docs**: state that routed entries do not carry the advisory lane's prune and timeout keys
- **validation**: register the routed-gate tests as a validation-broker root dependent
- **validation**: bound the routed gh-actions backend's git calls like the advisory lane
- **validation**: reclaim the uv cache only on a quiet host and never on CI
- **validation**: reclaim per-tree workspace-package builds from the uv cache automatically
- **docs**: define runbook variables and harden the wrapper push script
- **validation**: close a routed gate whose start fails part-way, and adopt review nits
- **ci**: retry apt-get and re-download on sha256 mismatch in validate-setup, never accepting a bad hash
- **validation**: harden attested records and require every expected trust check
- **validation**: pass the submit target to the read filter and pre-check trust first
- **validation**: refuse malformed Sigstore material instead of raising
- **validation**: make route ledger reclaim race-safe, detect pid reuse and expire unverifiable owners
- **config**: show a credential-shaped trust entry name as <name> in schema error locations
- **config**: never print a credential-shaped trust entry name in a routing finding
- **config**: honor the host routing off switch and refuse credential-shaped routing values
- **validation**: a non-string landing_boundary phase is finish
- **validation**: refuse a validator path that is not a regular file
- **beads**: hold the per-store push lock around fence_data and bh bd dolt pushes
- **beads**: force BD_DOLT_AUTO_PUSH=false on every bd process bh spawns (bh-0j84u0)
- **beads**: one flock per Dolt store around every bead-state push
- **work**: bound every advisory-lane git and gh call and prune expired validate refs daily
- **work**: report a never-pushed container tip at finish as info, not a warning
- **doctor**: classify the native/ home entry as known

### Refactor

- **work**: pass an explicit target_ref from every validation caller

## v0.48.0 (2026-12-13)

### Feat

- **validation**: add the gh-actions RemoteBackend over recorded API fixtures
- **validation**: push an already-built request and delete one validate ref
- **config**: warn that Pants is deprecated and stop gating build verify on pants.toml
- **validation**: push the validate ref for a submitted commit, verify it, prune after 7 days
- **validation**: define the advisory remote-validation contract
- **validation**: advisory remote-run records that never satisfy a gate

### Fix

- **validation**: key runner applies the isolation port's gate allow-list to unfenced steps on the local engine
- **validation**: keep bh's own credentials out of every fenced lane
- **validation**: the isolation port owns the env allow-list and the scratch TMPDIR on every engine
- **architecture**: make compare-live always informational and rc 0
- **architecture**: fail the impact-map key when the snapshot disagrees with the tracked catalog
- **test**: state the spawn wait limit's basis honestly and clear the holder note on release
- **validation**: keep a genuine shard failure and refuse a vacuous collect in reconciliation
- **validation**: repoint package justfiles to native pytest and tighten pants-removal guards
- **toolchain**: resolve the Pants launcher lazily and ignore optional pants paths in the Typer tree check
- **architecture**: read the attest catalog from a committed snapshot, not live bh config
- **validation**: refuse undecodable JUnit encodings and retire stale advisory shard splits
- **config**: derive the current config fan-in counts instead of committing them
- **architecture**: record import-cycle edges per edge instead of a committed aggregate
- **tests**: declare reads_repo for the HQ frame sandbox spawn and tighten the anchor allowlist loader

### Refactor

- **isolation**: ask the port whether this run is fenced or can nest a fence, not the marker variable
- **validation**: the isolation-runner port, a stdlib front door, and bwrap and none adapters

## v0.47.0 (2026-12-11)

### Feat

- **oracle**: fail an edited, dropped or reordered line of the switch audit log with a gate script
- **catalog**: refuse always-delegate operations and unaudited ownership-table changes at build time
- **oracle**: anti-cheat gate checks for ported commands
- **catalog**: wire types for the M3 result schema, Python json.dumps bytes and the jsonout envelope
- **catalog**: generate passthrough settings and the policy's flag spellings
- **catalog**: compile the operation catalog into the crate and generate the command tree
- **work**: bh work refresh <epic> performs the lifecycle container refresh without dispatching a child
- **validation**: record admission wait and host load in every validation run record
- **validation**: rerun prior failures after a fix as developer-only feedback
- **validation**: work.validate.fail_fast string entry beside BH_VALIDATION_FAIL_FAST
- **work**: promote main from an attested-green staging tip in shared mode
- **oracle**: declared refusal error kind with exact stderr
- **oracle**: make the fixture template part of the corpus, picked per operation
- **oracle**: parallel replay runner with per-case fixtures and a release drift gate
- **oracle**: first-party effect dumpers for beads, git, config layers and fake-service logs
- **oracle**: compare errors by kind, with a defined bd-passthrough kind
- **oracle**: named noise normalizers, each printed on the verdict's first line
- **oracle**: replay case format with digests and full provenance

### Fix

- **validation**: select the source-compile test for a packages-only change
- **hq**: remove the invalid escape in the hq_sql_session docstring
- **oracle**: close the anti-cheat gate's crates-only, spawn-form and baseline-shrink bypasses
- **tests**: format the guard and wrap the policy doc line
- **config**: stop plugin_root re-reading the rejected package-anchor manifest
- **tests**: CLI_ROUTE_CASE uses the retained diamond shape
- **scripts**: fail transport composition --check under a failing git and on pinned-field drift
- **work**: measure selective validation from the fork point in local mode
- **validation**: resolve high-water root spans over the base receipt's key scope
- **validation**: record admission facts and summary on the non-selective check path
- **validation**: accept the admission argument in the recipe workspace
- **hive**: the open-policy bd write classifier knows every bd global value flag
- **guard**: open + shared admits an unenrolled host only on a lease held elsewhere
- **work**: keep the writer bounce argv, and say bounced only when the state write landed
- **work**: require every root source module to select the root pytest keys (bh-i6qhl1)
- **hive**: keep a frame-ref conflict row's primary key as a tuple
- **oracle**: report unreadable files as labels and redact the host values in the leak scan
- **oracle**: read scanned files leniently and cover copy_template and TemplateCache.get in the builder digest
- **oracle**: keep host values out of failing frames, cover the whole builder in its digest
- **oracle**: record config bytes and tool versions, name leaks without printing them
- **oracle**: flag an empty drift table, keep unrun cases out of DRIFT, isolate TMPDIR
- **oracle**: order symmetric alias ties by individualising, and keep dependents as edges
- **oracle**: record which refs each git ref contains and declare the integration ref
- **oracle**: require declared loosenings and snapshot bead ids before every run
- **oracle**: alias only minted bead ids and keep nested bead keys
- **oracle**: parse config layers as bh does and keep their YAML types
- **oracle**: record each git ref's merge base against the integration branch
- **oracle**: flag a plain-callable effects dumper as undeclared
- **oracle**: resolve the fleet layer path without importing the config module
- **oracle**: declare every effects-dumper loosening and close the masking gaps
- **oracle**: scan every group leaf line and test via the real CLI handler
- **oracle**: require a lowercase letter in class names, bd-only passthrough
- **oracle**: scope and pin bd-passthrough, tighten exception kinds
- **oracle**: fingerprint the revision guard and tighten the Dolt hash form
- **oracle**: narrow the revision, worktree and lease normalizers and pin their patterns
- **oracle**: close the digest and empty-corpus bypasses in the replay case format

### Perf

- **beads**: held DB-API session for the fence engine behind BH_FENCE_HELD_SESSION
- **beads**: route-aware bead and config reads over the open Beads session
- **fence**: one bd sql per BdServerEngine batch; drop the stale ';' refusal
- **tests**: allocate stateful sandbox directories in O(1)
- **validation**: run submit's keys side by side, as check and finish already do
- **tests**: build integration templates once per worker, not once per module visit
- **config**: reuse the verified HQ effective config across bh processes
- **test**: run the integration lane on 24 workers on the slots path (bh-rhedjj)

## v0.46.1 (2026-12-08)

### Fix

- **work**: recognise reviewed leaf and batch bubbles already on the epic base
- **host**: classify bead stores by an engine probe, not directory presence
- **worktree**: warn when git worktree discovery fails instead of reporting empty
- **pants**: reclaim the cache root of an ephemeral verify checkout at teardown
- **host-provision**: dry-run exits nonzero on a failed step and mirrors the pull-only skip
- **host-provision**: dry-run bead sync preflights peers through the read-only status seam

## v0.46.0 (2026-12-08)

### Feat

- **work**: approve and bounce join the work.beads.route cohort with a bd route (bh-vx6qni.6)
- **hive**: open + shared records review state as a label swap and comment event off the writer (bh-vx6qni.4)
- **hive**: frame-ref merge takes rows whose two sides changed different cells (bh-vx6qni.4)
- **hive**: open + shared allows review-gate create, gate resolve and commit linkage off the writer (bh-vx6qni.4)
- **work**: non-writer merge and finish under open + shared take a host-local lock, not the bd merge slot
- **work**: overlap and double-claim warnings for open hives (bh-s295ru)
- **work**: shared-mode land onto the fetched integration tip with a lease push and bounded retry (bh-4nozqp)
- **worktrees**: shared-mode worktrees fork from the fetched origin integration branch (bh-fk2xdd)
- **hive**: add work.integration.mode and let open + shared execute and publish off the writer
- **arch**: generate a checked module inventory with a path-to-module helper and drift check

### Fix

- **work**: a non-writer merge bounce records review:changes-requested through the state port
- **release**: no fetch in a failed push, scope release text to tagged pushes, tighten bump match and push-remote check (bh-ox5obz)
- **release**: fetch and compare origin before a shared-mode release, reject a moved origin atomically (bh-ox5obz)
- **work**: measure beads against origin/<integration_branch> in shared mode (bh-vx6qni.3)
- **arch**: enforce inventory totality in the gate and run the drift check from the packages and rust keys

## v0.45.2 (2026-12-08)

### Feat

- **runtime**: staging verifies the installed artifact against its per-artifact catalog row and seals artifact_verified (bh-do0bcq)
- **hq**: per-artifact release catalog rows from the release run's build provenance (bh-crgwa7)

## v0.45.1 (2026-12-07)

### Fix

- **tests**: give every test its own seeded Dolt root (bh-m3bp1q)

## v0.45.0 (2026-12-07)

### Feat

- **config**: fleet_reader_guard refuses a new fleet key while a switch is pending or held (bh-l1jpac)
- **host-runtime**: runtime alerts in /health and the control record
- **host-runtime**: status shows held-for and the held_max alert
- **sync**: hive.sync batch auto-commit, daemon auto-push and auto-pull, bh work close --await-sync (bh-midl0)
- **hive**: bh hive frames status|merge|resolve; doctor and hq why report held frame refs (bh-sfp9o.5)
- **hive**: merge open-policy frame refs into main without --strategy (bh-sfp9o.5)
- **hive**: hive.write_policy fenced|forward|open with profile defaults; open writes on the replica (bh-sxhnq)
- **hq**: elected-tenure cache in the host daemon, commands read it instead of HQ (bh-ofszz)
- **wire**: exempt only the hq.placement hidden-to-visible flip from the same-major catalog gate (bh-vl0r3)
- **hq**: self-placement for bh host lease adopt under the open and trusted trust profiles (bh-vl0r3)
- **hq**: enforce each trust profile's admission rule; hq.admission_policy manual|open (bh-sfp9o.4)
- **hq**: bh hq why profile layer reports a refused trust-profile override (bh-bc2rj)
- **hq**: hq.trust_profile fleet key with open, trusted, verified and attested profiles (bh-bc2rj)
- **hq**: bh hq why <hive> names the refusing layer and its fix (bh-4pki5)
- **fleet**: host.roles as a composable set of capability bundles (bh-t1xwp)
- **hive**: hive.adopt_existing reads the store's own prefix and project id on add and onboard (bh-m2irb)
- **hq**: guard_capability in front of every write verb, author consulting identity, admission and cordon only
- **host**: bh host runtime adopt and unadopt; install refuses a launcher-fronted unit
- **runtime**: crash-loop backoff before exec outside a switch
- **host**: health gate, load-inconclusive hold, control-record refresh and host config freeze
- **runtime**: bh-host-launch ready, the compare-and-set attempt.ready writer the daemon calls
- **host**: bh host runtime launcher-restore, launcher timings in runtime.json, and wire release 2.41.0
- **runtime**: bh-host-launch start mode: start-time reconcile, start rules, attempts, unplanned-exit counting and rollback
- **host**: bh host runtime stage, and status/switch/confirm/rollback/prune as thin wrappers over bh-host-launch
- **runtime**: status and reconcile read an unopenable switch.json or pointer as unreadable
- **runtime**: read-only Python reader of switch.json and runtime.json, repaired through bh-host-launch reconcile
- **runtime**: add the release pointer primitive and bh-host-launch subcommands
- **config**: make `config validate` exit codes distinguish outage from refusal
- **host**: units resolve through a stable path and every long-running bh process reports its own version

### Fix

- **config**: floor null admission_policy and keys inside list entries (bh-q2tud6)
- **config**: fleet reader guard floors widened values, not only new keys (bh-q2tud6)
- **config**: row-specific recovery and a frame label in the fleet switch refusal (bh-l1jpac)
- **guard**: ask only frame eligibility, not the lease, on the open passthrough
- **guard**: consult frame eligibility before the open-policy and forwarded allows
- **guard**: keep main's full claim checks when no trust profile grants the narrowing
- **onboard**: seed the attach-case config.yaml after an adopted bootstrap
- **guard**: consult main's local_only_owner predicate for every capability
- **hq**: keep the elected-tenure cache off for a fleet with no trust profile
- **config**: read bh hq why and self-placement config through a consumer port
- **hive**: keep metadata.last_import_time frame-local in the frame-ref merge (bh-midl0)
- **hq**: flush the trusted-mode banner so it always precedes command output (bh-ofszz)
- **hq**: trusted-mode frames honour the committed trust profile as-is, raises included (bh-bc2rj)
- **forward**: passthrough writes and forwarded claims reach the primary
- **fence**: provision a pulled replica's bh_local_ident on demand
- **forward**: grant forwarders SELECT on bd's recursive CTE names
- **report**: surface bd's whole error instead of the first line of its JSON
- **config**: host.forward is a host-local key
- **host**: gate carry advice on frame, harden adopt temporaries and test the stage wiring
- **host**: stage carries allow_unverified_launcher into later seals on non-frame hosts
- **host**: unadopt never removes a unit backup when the adoption record is lost
- **host**: unadopt restarts the restored unit once its pre-adopt links are back
- **host**: finish an interrupted adopt, reload on repair, keep an existing launcher, guard unadopt
- **runtime**: harden the release pointer against hostile layouts and root
- **docs**: wrap the config validate exit-code paragraph
- **config**: treat an unrecognized SQL document path as a schema refusal
- **config**: classify SQL-route document refusals as schema refusals in config validate

## v0.44.4 (2026-12-04)

### Fix

- **hq**: refuse an unsigned api authority with the trusted-pin text even without an operator key
- **hq**: judge session-evidence freshness by server time in the SQL reader guard

## v0.44.3 (2026-12-04)

### Fix

- **hq**: let a host pinned trusted learn a key-less trusted fleet on the api route
- **hq**: name the trusted pin when a signed api host refuses an unsigned authority
- **hq**: show other frames fresh in host list from hq-service liveness
- **hq**: attest a service-route frame's release and require fresh session evidence
- **heartbeat**: point a non-admitted release refusal at the rotation runbook

## v0.44.2 (2026-12-04)

### Fix

- **hq**: take a frame's principal from hq-service and honour principals_kept on rebind

## v0.44.1 (2026-12-03)

### Fix

- **hq**: fleet config publish names the consequence and exact rebind commands

## v0.44.0 (2026-12-03)

### Feat

- **release**: repack dist archives into Homebrew bottles
- **release**: the standalone installer installs bh to ~/.beadhive/bin
- **release**: build, attest, verify and publish every artifact family, with a rehearsal mode
- **release**: release-assets.py checks the release's exact artifact set and auditwheel's tag
- **release**: platform-wheel.py refuses a macOS tag older than the binary's minimum
- **dist**: platform wheels repacked from the pure wheel with the Rust bh, and `just wheels`
- **dist**: python -m entry points for every command the shim runs
- **dist**: the shim runs the payload by module, and finds its own environment in the wheel channel
- **release**: bh release learns the Cargo workspace and the artifact set
- **setup**: detect a duplicate bh on PATH in setup check and doctor
- **dist**: tested spawn-and-wait with kill-only signal forwarding and a loop guard that survives spawn
- **dist**: acquire uv for the payload from a hash-pinned first-run download
- **dist**: install and check the payload per version with a stamp, four refusals and a first-run lock
- **dist**: the beadhive crate, a multicall bh binary that forwards to the Python payload
- **dist**: add the Cargo workspace with Decision 10 conventions
- **catalog**: ship the wire release in the wheel so the payload can report it

### Fix

- **release**: the checksum-list check skips dist's trailing empty line and wants exactly 3 archives
- **release**: an exact checksum list, source-ref verification and no curl-piped rustup
- **hq**: the release catalog imports the pure wheel when PyPI lists platform wheels
- **release**: the bump receipt requires server.json to name the new version
- **dist**: compile the wheel test helper Env::python on Unix only
- **dist**: the wheel channel needs a RECORD that owns the shim, and runs the owner's Python minor
- **release**: recognise the real bump file set and a Cargo-only preview
- **doctor**: report a non-warning duplicate bh in the Install section
- **setup**: make the duplicate-bh scan read-only and crash-proof
- **release**: sync mode no longer compares the previous HEAD tag
- **dist**: hold stdin while waiting for a signalled probe, start the forwarder before the child
- **dist**: make the payload install crash-safe and hold its lock through uv
- **dist**: drop the shim loop guard at payload startup and classify payload/
- **dist**: make the shim tests ETXTBSY-proof and name the shim in the loop refusal
- **dist**: stop the shim exec'ing itself, skip non-executables and tighten build checks
- **build**: run cargo-deny directly in rust-deny and correct the mise pin comments
- **validation**: prefer the mise-pinned cargo-deny and address review nits
- **validation**: make the rust recipes find their toolchain and honour the grant first
- **catalog**: leave editable builds unstamped and clean up the staging dir

### Refactor

- **dist**: make uv a prerequisite and put the self-download behind uv-download

### Perf

- **dist**: a G1 quiet-host case for warm shim overhead in both channels

## v0.43.0 (2026-12-02)

### BREAKING CHANGE

- Intel macOS is no longer supported.

### Feat

- **plugins**: a stdlib-only beadhive-plugin-sdk package for bh-plugin/1 plugins
- **plugins**: the Python host side of bh-plugin/1, off by default (bh-icjn2i)
- **plugins**: record bh-plugin/1 conformance fixtures and settle its three open rules
- **setup**: drop Intel macOS support — setup check and the setup guide refuse it
- **plugins**: publish the bh-plugin/1 contract in wire release 2.39.0

### Fix

- **validation**: make attest-rust fail when it cannot run and honour the grant
- **plugins**: a provider's own wire error is a typed error, never invalid params
- **plugins**: classify SDK failures by whether the provider ran, and fence stdin
- **plugins**: match the home-stop rule to its docs and stop a 120 s test (bh-icjn2i)
- **plugins**: walk the whole plugin path for symlinks, secure-path style (bh-icjn2i)
- **plugins**: malformed errors, overflow uid and link holders in the process host (bh-icjn2i)
- **plugins**: close the remaining review gaps in the process host (bh-icjn2i)
- **plugins**: harden the process host after review (bh-icjn2i)
- **plugins**: make bh-plugin/1 full duplex, coalesce credit and refuse an unnamed bytes path
- **setup**: ignore a stale unsupported-platform cache and point back to setup check
- **setup**: tell Rosetta users the real remedy and surface the platform at the gate
- **plugins**: refuse port signatures and defaults the payload generator cannot publish

### Perf

- **plugins**: compose the bh plugin groups only for bh plugin, not for every command
- **cli**: cache the work leaf inventory per process
- **cli**: run every bh work leaf on a work-only command tree
- **config**: import the HQ document validator on first validation

## v0.42.6 (2026-12-01)

### Fix

- **deps**: raise the mcp floor to 1.27.2 and make the dependency guard fail closed
- **deps**: declare the five transitively-resolved modules and guard against recurrence
- **work**: commit inline and start the background push child safely

### Perf

- **validation**: parse each run manifest once per selective validation
- **work**: let assign and submit push bead state in the background

## v0.42.5 (2026-11-30)

### Fix

- **hq**: test the plane's kept-principal record and tighten the review wording (bh-witi14)
- **hq**: report ambiguous registry rows and remind that a SQL-only rebind keeps the provisioned principal (bh-witi14)

## v0.42.4 (2026-11-30)

### Fix

- **hq**: allow a SQL-route frame rebind in an SQL-only fleet; keep the provisioned principal

## v0.42.3 (2026-11-30)

### Fix

- **hq**: judge each rebound slot by its own revision and report the rename on apply
- **hq**: refuse a frame rebind that would orphan the frame's route, show both principals

## v0.42.2 (2026-11-30)

### Fix

- **host**: say so when git workspace update was held for archive candidates
- **host**: publish a registration on its own; provision lists and refuses archive candidates

## v0.42.1 (2026-11-29)

### Feat

- **hq**: accept Dolt 2.7.7 at the HQ SQL identity checks, keep 2.3.5

### Fix

- **hq**: name the refused Dolt server version at every identity check (bh-arwla)

## v0.42.0 (2026-11-29)

### Feat

- **runtime**: optional Gas City runtime package, tmux sessions host loop seats (bh-1kvun)
- **config**: checked host and per-hive settings for third-party plugins (bh-ztn8n)
- **runtime**: a seat manager that outside runtimes launch to run a loop-scheduled seat
- **hq**: publish the signed registration on hq.route api (bh-igd1m)
- **guard**: name the writer's incarnation state and its recovery in the fence refusal
- **fleet**: name the writer placements an incarnation change leaves behind
- **hq**: report whether the head is signed in authority status
- **host**: add read-only `bh host release-check` to ask before switching a frame

### Fix

- **runtime**: end a started Gas City turn only once its process is gone
- **runtime**: end Gas City turns whose seat manager never starts
- **toolchain**: stop advising bd from HEAD
- **test**: keep plugin-settings and runtime tests independent of installed workspace plugins
- **runtime**: refuse a missing seat program before claiming a bead (bh-hywm7)
- **runtime**: a broken conformance hive invalidates the run
- **runtime**: conformance kit fails a runtime that never records a result
- **toolchain**: point Dolt template and advice at 2.3.5 (bh-ya8hk)
- **hq**: allow-listed read errors and a truthful hq publish step (bh-igd1m review)
- **fleet**: never print a placement read failure's raw message
- **guard**: bound the refusal's HQ status read and say what it reads
- **guard**: parse bd's real global flags so none can hide a write
- **guard**: apply the writer fence on every bd write path through bh
- **lease**: let --force reach the takeover path; refuse it up front on hq.route api
- **hq**: show proposed_spec and current_spec in release-policy plans
- **heartbeat**: print the real session failure and refusal code, secret-free

### Refactor

- **localloop**: share the seat launch plan and its journal records
- **hq**: one supported-Dolt-version check for HQ SQL identity fences (bh-bwo53)
- **cli**: register bh bd from one module both trees can import
- **fleet**: keep writer_placement free of bh imports
- **heartbeat**: name the beat's release admission rules so they can be shared

### Perf

- **config**: restore recording provenance layers in one pass
- **hq**: hash a shared server/client interpreter once per policy check
- **config**: validate an empty settings layer once per process
- **config**: record provenance layers in one pass
- **config**: reuse env settings while the environment is unchanged
- **contracts**: skip repeated canonical checks of identical payloads
- **wire**: reuse a catalog validation pass for identical bytes
- **contracts**: read gateway declarations once per inventory build
- **cli**: give bh bd a fast startup path without the full command tree
- **wire**: reuse a passed check_schema for byte-identical schema content

## v0.41.0 (2026-11-26)

### Feat

- **runtime**: add LocalRuntime.run_for read accessor for a handle's run
- **runtime**: conformance-kit loop probe over BeadHive's real loop
- **runtime**: persist adoptable runtime handles and adopt live sessions on restart
- **runtime**: LocalLoop drives every seat through runtime.schedule/observe
- **runtime**: work.runtime syntax-only at load; beadhive.runtimes entry points (bh-igvro, bh-a68gk)
- **dispatch**: work.dispatch.loop bh|gc with delegated status and owner-naming refusals
- **runtime**: beadhive.runtime.conformance contract kit for third-party runtimes
- **runtime**: bead-metadata outcome sink for non-child seat sessions
- **runtime**: call on_gate_resolved from the loop's gate pass with a GateResolution
- **runtime**: name-keyed work.runtime registry mirroring claim_authority
- **config**: hq.path key relocates HQ and its adjacent state out of BH_HOME

### Fix

- **demos**: port both operator demos to the runtime seam
- **config**: report the work.runtime syntax message at load, quiet the runtime load log
- **bd**: accept dev builds at the claim floor via one shared version rule
- **runtime**: refuse to adopt a handle whose claim lease has expired
- **runtime**: keep the cap's failed answer; never write a harvested cause twice
- **runtime**: conformance kit runs without pytest (lazy suite import)
- **hq**: read an unheld empty api hive lease as no lease
- **runtime**: write a terminated-by-signal outcome record in the bead sink
- **doctor**: render delegated (loop: gc) dispatch state instead of healthy
- **runtime**: exclude the kit-only sink round trip from the conformance verdict
- **dispatch**: fail closed when releasing a gc-owned claim fails
- **dispatch**: skip dispatch-owner:gc members on the atomic and epic next routes
- **runtime**: keep the runtime name registry and gate watcher boundary-clean
- **registry**: suppress hub prune on malformed fleet entries and surface skips
- **registry**: adopt entry_triplet at the remaining raw fleet-entry index sites
- **dispatch**: fail clean on a triplet-less entry for enable/disable/logs/runs --hive
- **dispatch**: render an error row for single-hive status on a triplet-less entry
- **dispatch**: render an error row for triplet-less fleet entries
- **config**: read hq.path without a layered load; refresh config ledgers
- **host**: print status/stop/start recovery ladder when beads start is refused
- **claim**: refuse an old bd cleanly instead of a raw BdTooOldError traceback
- **claim**: conform to bd atomic --claim; drop not-a-CAS assumptions

### Refactor

- **runtime**: move the protocol surface to a leaf module, breaking the localloop cycle
- **runtime**: LocalRuntime reaches loop launch and harvest parity
- **registry**: entry_triplet at the registry core and mutating fleet-entry sites
- **registry**: adopt entry_triplet at the remaining raw fleet-entry index sites
- **runtime**: make beadhive.runtime a package

## v0.40.5 (2026-11-24)

### Feat

- **hq**: signed admission and can_sign operator plans for hq-service v0.1.4

## v0.40.4 (2026-11-24)

### Fix

- **hq**: skip the Gateway wrong-kind 403 on the route=api join's other seat's half

## v0.40.3 (2026-11-23)

### Fix

- **hq**: publish a route=api host manifest with its rebind in one signed operator step
- **config**: strip fleet-only host keys when hq.route switches to api
- **host**: withdraw an unserved manifest on route=api and report publish status in host init

## v0.40.2 (2026-11-23)

### Fix

- **hq**: stop reporting a false history fork when the floor is >64 commits behind

## v0.40.1 (2026-11-23)

### Fix

- **hq**: present mTLS client cert via one SSLContext in adapter_from_config

## v0.40.0 (2026-11-21)

### Feat

- **host**: host init publishes frame_id, instance_ref, release and capabilities so a route=api frame can join (bh-6se58.3)
- **hq**: SQL plane retirement guard - HQ SQL openers warn on route=api
- **hq**: route operator rebind, release-policy and release-catalog import/verify through hq-service on route=api (bh-lejfy)
- **hq**: hive-lease claim, renew, release and packup through the port on route=api (bh-h9dn1)
- **hq**: api eligibility, config and hive-lease reads bound to the signed authority (bh-h9dn1)
- **hq**: join and provisioning through the HQ port on route=api (bh-obhfx)
- **hq**: frame liveness on route=api with no SQL frame runtime (bh-65s71)
- **hq**: control_plane() and attach_fleet_config honor hq.route; api-backed plane for route=api (bh-e437a)
- **hq**: verify authority signature and restore floor on route=api reads

### Fix

- **host**: require beadyard_id on every api route resolution (bh-wyofx)
- **test**: build the frame-bridge wheel against the real uv cache (bh-bj5yy)
- **hq**: re-sync the api adapter and plane shapes with hq-service v0.1.0 (bh-21vpt)

## v0.39.0 (2026-11-19)

### Feat

- **hq-service**: order renew before evidence and add a default-off session dual-write flag (bh-a3369)
- **hq-service**: route session renew and conformance evidence through the HQ port behind hq.session_via_port (bh-osom7)
- **hq-service**: wire the frame beat source and signing key into the api adapter (bh-1bsvh)
- **hq-service**: post session evidence in the shape hq-service accepts (bh-xtznm)
- **hq-config**: publish canonical fleet.json beside fleet.yaml in the SQL config store (bh-vrqne)
- **hq-service**: send a frame-signed canonical FrameLease on session renew (bh-nqr4b)
- **hq**: send the provisional D3 admission intent from the hq-service adapter (bh-exm7k)
- **wire**: publish wire 2.33.0 for local-only hives and allow their parameters in the compat gate (bh-sj2bf)
- **doctor**: report registered hives that are unpublished and not local-only (bh-sj2bf)
- **host**: bh host retire refuses while the host owns local-only hives (bh-sj2bf)
- **hive**: local-only onboard, bh hive replicate and bh hive repair --local-only (bh-sj2bf)
- **hive**: MIN_LOCAL_ONLY_READER rollout floor for local_only writers (bh-sj2bf)
- **lease**: only a local-only hive's owner may lease or claim it (bh-sj2bf)
- **heartbeat**: hives-ready skips local-only hives owned by another host (bh-sj2bf)
- **config**: managed_repos[].local_only marker and registry helpers (bh-sj2bf)
- **hq-port**: register_incarnation takes a per-call login_secret callable (bh-l3ne7)
- **onboard**: tri-state push-access probe; refuse when access cannot be confirmed (bh-9eua2)
- **hq**: private history read, stateless read_result, deadlines on config publication (bh-ygm4s)
- **hq**: SQL adapter behind the HQ lifecycle port, registered as the default route (bh-v3dyp)
- **onboard**: bootstrap a replica on a busy executor without stopping other bd servers (bh-pjhwe)
- **hq**: add the hq-service adapter over the Gateway hq plane and hq.route selection

### Fix

- **hq-service**: own a monotonic renew seq locally and resend unanswered beats byte for byte (bh-1bsvh)
- **worktrees**: keep macOS default root out of purged $TMPDIR and repair gutted worktrees (bh-uwlsw)
- **heartbeat**: remeasure a failed hive before publishing hives-ready and log failures locally (bh-7akxs)
- **hive-ready**: resolve .beads and claude settings against the probed repo root (bh-9grrq)
- **hive**: local-only review fixes - retire decorator, tri-state origin probe, replicate rollback and recovery, fail-closed legacy guards (bh-sj2bf)
- **onboard**: bootstrap furnished hives with tracked dolt.shared-server on a busy executor (bh-jktzj)
- **hq**: map receiver, placement, probe, schema, signature and enforcement errors in the SQL adapter (bh-kmnww)
- **hq**: report 5xx on non-idempotent hq-service writes as outcome-unknown (bh-y5qnx)
- **hq**: refuse a signer-returned unsigned marker on an enforced host (bh-v3dyp)
- **hq**: refuse with a version-mismatch reason when the binding predates the authority state
- **hq**: refusals surface the underlying validation error

### Refactor

- **hq**: grant rules as a pure function and a typed AdmissionRequest on the HQ port (bh-exm7k)

## v0.38.0 (2026-11-14)

### Feat

- **wire**: publish wire 2.32.0 for the backfill decide --select parameters and allow them in the compat gate (bh-espkv)
- **backfill**: document decide --select and backfill.decisions.select_max (#162)
- **backfill**: bh backfill decide --select records one decision for many units (#162)
- **backfill**: the merge fallback never releases an operator decision (#154)
- **backfill**: hidden-commit reporting, opt-in merge fallback and commit-based merge identity (#154)
- **backfill**: doc attachment cap, rename guard, candidate ranking and opt-in own-add tier (#157)
- **backfill**: merge-unit titles, merge types, merge_types and branch-sync noise (#154)
- **backfill**: git reader exclude_revs boundary, tag scope and filters, explicit since_date (#159)

## v0.37.1 (2026-11-14)

### Fix

- **backfill**: stamp a configurable priority (default 2) on every bead a create-mode apply makes (bh-ohzms)
- **backfill**: write edge targets before the beads that reference them in an apply (bh-dvb8s)

## v0.37.0 (2026-11-13)

### Feat

- **backfill**: append in_progress and close transitions to open backfilled beads (bh-1vkff.3)
- **backfill**: per-unit operator decisions recorded in the bead store and honoured by re-runs (bh-2sicb)
- **backfill**: per-hive backfill config via backfill.hives.<prefix>
- **backfill**: take a created doc bead's status from the doc (bh-f4t6r)
- **backfill**: exclude patterns for the docs and planning readers (bh-pieo5)

### Fix

- **backfill**: a docs-only propose run skips units with no evidence moment (bh-uysl1)
- **backfill**: collapse roadmap names that resolve to one file (bh-29lke)
- **backfill**: report and revive the beads a failed create apply retires
- **backfill**: use default_factory for Mapping field defaults so bh loads on Python 3.11

## v0.36.0 (2026-11-12)

### Feat

- **backfill**: run the created-bead gap fill after bh backfill history apply
- **backfill**: build the history pipeline on HistoryPass and backfill_create
- **backfill**: HistoryPass takes the B5 runtime (judge, prior, cost preview)
- **backfill**: bh backfill history / collate / view with history config models
- **backfill**: timeline gapfill scoped to beads created by a backfill run
- **backfill**: create mode needs no new_threshold; document converged-run reporting
- **backfill**: create-mode options for a hive (origin:backfill, identity triplet, explicit prefix)
- **backfill**: history pass collates and projects units, with opt-in create mode
- **beadlog-sources**: align projector source labels with the existing corpus
- **beadlog-sources**: project collation units to proposed BeadLog events
- **beadlog-sources**: planning reader with PlanningFormat port, GSD and roadmap adapters
- **beadlog-sources**: normalize doc status, date, owner and supersedes
- **tracker-github**: snapshot fetch and github source reader
- **backfill**: LedgerDirectory adapters for bd routes and the hive registry
- **beadlog-sources**: HTML DocFormat adapter and HTML layout presets
- **beadlog-sources**: docs reader with DocFormat port and markdown adapter
- **beadlog-sources**: git reader for commits, merges and tags as change and release-marker artifacts
- **backfill**: read the B5 collation verdict shape in backfill verdicts
- **backfill**: bh backfill verdicts reviews recorded judge verdicts
- **backfill**: bh backfill judge setup (extra, secret-store key, probe)
- **beadlog-sources**: collate B5 identifies units against the baseline
- **beadlog-sources**: collate B6 derives unit status, dates and status conflicts
- **beadlog-sources**: collate B4 attaches design records to work units
- **beadlog-sources**: record effective collate options in bdlg.collation/1
- **beadlog-sources**: collate B3 clusters artifacts into work units and area epics
- **beadlog-sources**: collate B1+B2 indexes and reference resolution
- **beadlog-sources**: LedgerDirectory port for cross-ledger bead-id resolution
- **beadlog-sources**: SourceReader port, beadlog.readers registry with built-in fallback
- **beadlog-sources**: Artifact/Ref evidence model and bdlg.evidence/1 corpus (bh-ed0t3)

### Fix

- **beadlog-sources**: B5 treats a unit with no baseline candidate as NEW (derived)
- **impact**: map the create-mode root test to the backfill libraries
- **intake**: key the epic-child report role on binding and intake disposition, not origin:
- **beadlog-sources**: keep roadmap plan-item keys stable across incidental edits
- **beadlog-sources**: keep "superseded by" out of supersedes
- **backfill**: register the ledger adapter tests for beadlog-sources impact
- **backfill**: make judge setup install opt-in via --install
- **beadlog-sources**: B5 verdicts mint no labels
- **beadlog-sources**: make the B6 clock conflict rules opt-in
- **hq**: keep session provisioning additive at an unchanged authority sequence
- **onboard**: publish the bead database before registering the hive fleet-wide
- **conformance**: skip hives whose frame_policy excludes this frame in hives-ready
- **beadlog-sources**: version-stable evidence ids and day-precision declared dates (bh-ed0t3)
- **beadlog-sources**: require an explicit id_prefix for minted ids; drop modal_prefix

### Refactor

- **beadlog-sources**: read the docs strategy's back-ref lines through the shared docs parser
- **beadlog-sources**: read the git-commits strategy's history through the git reader
- **beadlog-sources**: read the planning strategy's GSD tree through the reader's adapter
- **beadlog-sources**: use shared tokens and record token_mode in git reader
- **beadlog-sources**: share bead-token recognition and record token_mode

## v0.35.11 (2026-11-11)

### Fix

- **intake**: add work delivery sweep to find and clear a stray delivery value
- **doctor**: report closed-report end states and stray deliveries in intake_reports
- **intake**: scan closed reports for an open issue and an abandoned completion notice
- **work**: epic landing never plain-closes a bound adopted report

## v0.35.10 (2026-11-11)

### Fix

- **intake**: backfill-close recovers tracked reports closed locally while their issue is open
- **intake**: completion drafts the milestone reply with an issue close before a bound report closes
- **intake**: triage apply drafts the reply of a tracked or new proposal
- **intake**: labels sync includes closed reports whose issue is still open

## v0.35.9 (2026-11-10)

### Fix

- **validation**: self-heal a lost verdict pointer from its completed-green run manifest (#89)
- **work**: open or adopt the PR at a gh:pr submit and gate on its number
- **bd-cli**: pass --await-id through the gate_create route
- **work**: count only first-parent commits over base in the submit history guard
- **work**: land and mark-landed close a bead whatever its assignee seat
- **escalate**: title from the first line, full message as the description, bd errors intact

## v0.35.8 (2026-11-10)

### Fix

- **config**: regenerate the config schema, contract inventory and structural metrics for the pace keys
- **intake**: wire the write pacer per send command, the two pace keys and the SIGINT stop at the composition roots
- **intake**: pace every outbox write request through a host ledger and stop the batch on a rate limit, the hour, an interrupt or an error
- **tracker-github**: give the adapter's transport a write gate and a wait observer for the host's pacer
- **cli**: configure logging in the root callback so the intake fast path renders every record
- **cli**: run the outbox, thread and labels verbs without importing the full command tree
- **hq**: make the authority-expiry recheck interval configurable
- **intake**: report measured per-phase timings in the batch verbs' --json
- **intake**: take each report's binding from the outbox listing in send-approved
- **tracker-github**: read the org issue-field definitions once per command
- **tracker-github**: reuse one HTTP client per command for the outbox sends

### Refactor

- **cli**: move the root callback into cli_root and the intake handlers into work_intake_cli

## v0.35.7 (2026-11-10)

### Fix

- **deps**: allow typer 0.29 (typer>=0.12,<0.30)
- **cli**: parse duration flags with typer's public parser=

## v0.35.6 (2026-11-10)

### Fix

- **deps**: cap typer below 0.29

## v0.35.5 (2026-11-10)

### Fix

- **run**: opt-in per-invocation GitHub token cache, default off
- **intake**: one store read per hold and one hold per report in the batches
- **config**: drop two repeated reads from every one-shot command
- **intake**: one host evaluation per intake lock hold
- **hq**: memoize the pure parts of a frame-eligibility read
- **kernel**: parse the CLI declaration tables once per catalog build
- **intake**: draft a reopen only through the explicit bh work outbox reopen verb
- **intake**: send an issue.reopen before the reply that explains a corrected close
- **tracker**: add the issue.reopen write operation and IssueReopener to the port and GitHub adapter
- **intake**: a duplicate-of writes no delivery and rejected reports get no milestones

## v0.35.4 (2026-11-09)

### Fix

- **beads-client**: accept any bd >=1.3.0,<2 instead of exactly 1.3.0

## v0.35.3 (2026-11-06)

### Fix

- **intake**: outbox-id index, one-listing scans and a one-process send-approved batch
- **run**: read gh auth token first and probe gh auth status only on failure
- **config**: load the effective config once per one-shot invocation
- **work**: show and send the issue type and field changes in labels sync, review and outbox
- **intake**: project the issue type and Priority field beside the bh: labels
- **tracker-github**: set an issue's type and field values behind their own switches
- **tracker**: add the issue.type and issue.fields operations to the port
- **intake**: resolve every #N a reply mentions at triage check and relate bound reports
- **intake**: close a duplicate-of report as duplicate of its canonical's issue
- **tracker**: close a duplicate as duplicate of its canonical issue
- **work**: add bh work outbox backfill-close and the close kind to outbox approve and send
- **intake**: close the issue after the reply and labels for fixed, reject and duplicate outcomes
- **tracker-github**: close an issue with its reason behind write.issue_close.enabled
- **tracker**: add the issue.close write operation and IssueCloser to the port

## v0.35.2 (2026-11-06)

### Fix

- **packaging**: cap hishel<2 in beadhive[github]

## v0.35.1 (2026-11-05)

### Fix

- **intake**: wake a needs-info round only on reporter comments after its read
- **intake**: finish half-done triage applies, read-aware needs-info and report owners in checks

## v0.35.0 (2026-11-05)

### Feat

- **work**: publish bh work labels and triage in wire 2.22.0 and update the count and digest tests
- **work**: add the bh work labels and bh work triage verb groups
- **intake**: opt-in label refresh on disposition, link and milestone transitions
- **intake**: propose, review and apply-reviewed over stored proposals
- **intake**: LabelProjection service with fresh-label sync, define and batch-digest approval
- **intake**: review packets with full threads, global index and correction metrics
- **intake**: duplicate clusters and cluster-aware review batches
- **tracker-github**: labels.read and labels.define with a 204-aware write seam
- **config**: tracker-github labels flags and the intake.external.labels projection section
- **intake**: deterministic pre-apply proposal checks and a RepoFacts port (ancestry, computed fix version, changed paths)
- **intake**: proposal store on the report store port (CLI and API stores, memory store, conformance cases)
- **testing**: MemoryTracker and MemoryWorld support labels.read and labels.define, with conformance cases
- **intake**: registry-derived label catalog and desired-state projection
- **intake**: labels outbox record type with its own supersede group
- **tracker**: add labels.read and labels.define operations, LabelDefinition and repo-scoped write grants to the port
- **intake**: intake.proposal document with review verdicts, status machine and fail-closed codec

### Fix

- **tracker-github**: implement LabelPruner.delete_labels and bind it in the root narrowing view
- **test**: configure an owned prefix in the label-flags parse test

## v0.34.0 (2026-11-04)

### Feat

- **work**: add bh work investigate in wire 2.21.0 and list both links in thread show
- **intake**: add an investigates relation for reproduction work that never fires delivery milestones
- **work**: draft the started milestone from the claim hook and add delivery notices in wire 2.21.0
- **intake**: draft started, blocked and deprioritised milestones, drafts only
- **tracker**: define the port's one marker join and post through it from the GitHub adapter
- **work**: add bh work needs-info and wake behind default-off switches in wire 2.21.0
- **intake**: add intake:needs-info with wake-on-reply, and catch late links up on merged work
- **work**: add bh work thread show, ingest and considered, and cut wire 2.21.0
- **intake**: wire the outbox sender from the tracker plugin binding
- **tracker**: add the optional MarkerCodec port protocol and pass it through the bound adapter

### Fix

- **intake**: render, leak-check and digest the outbox comment over the posted bytes

## v0.33.1 (2026-11-04)

### Fix

- **doctor**: sweep intake holds on the bd CLI so doctor never needs the Beads service
- **intake**: serve the report store from the Beads service under work.beads.route
- **beads**: pass the list filters and include_dependents through BeadsSession
- **run**: resolve the effective config once per bh process for the child-env GIT_WORKSPACE fill
- **tracker-github**: cap timeout_seconds at 300 and refuse larger values at config load, set and the transport
- **packaging**: vendor the github and xtdb plugin packages into the root wheel so their extras resolve from PyPI
- **intake**: check an existing report's hold with one targeted read, not a scan of every gate

## v0.33.0 (2026-11-03)

### Feat

- **backfill**: --since-cursor on the published backfill timeline verb
- **backfill**: beadhive-beadlog-xtdb plugin and the beadlog.store capability, wire 2.20.0
- **backfill**: incremental cursors and opt-in continuous backfill after merges
- **backfill**: advisory coverage check in bh doctor and bh hive ready
- **backfill**: hive apply passes for the commits, docs and planning strategies
- **backfill**: bh backfill coverage with cached link-coverage state, wire 2.19.0
- **backfill**: XTDB BeadLog loader with monotone initial load, incremental mode and loss report
- **backfill**: XTDB as-of reader exports store state and history as BeadLog events
- **backfill**: beadlog-xtdb library with connection, layout (b) rows, transit and type discipline
- **beadlog**: add the erase-logical loader capability and its conformance rule
- **backfill**: planning source strategy in beadlog-sources
- **backfill**: docs source strategy in beadlog-sources
- **backfill**: git-commits source strategy in beadlog-sources
- **backfill**: run the gap fill from export --history when configured
- **backfill**: opt-in bounded dolt_history gap fill for pre-events-table beads
- **config**: add the default-off backfill.timeline.gapfill section
- **backfill**: bh backfill timeline and export --history, wire 2.18.0
- **backfill**: lifecycle timeline pass proposing metadata.lifecycle keys
- **backfill**: neutral bd events-table to BeadLog history events
- **backfill**: first-parent land parser and run-journal reader
- **backfill**: bd events-table and commit-date readers in beadlog-sources
- **backfill**: bh backfill command group and wire 2.17.0
- **backfill**: root bd StoreLoader with loss reporting over the neutral bd reader
- **beadlog-sources**: neutral bd baseline strategy re-emitting stored BeadLog ids
- **backfill**: generic plan/apply/audit engine lifted from complexity_backfill
- **beadlog-sources**: reconcile, judgment engines and the standalone beadlog CLI
- **config**: add the default-off backfill.judge section
- **beadlog**: loader-conformance kit and in-memory reference store
- **beadlog**: reproducible .bdlg archive writer and streaming untrusted-input reader
- **backfill**: scaffold beadlog, beadlog-sources and beadhive-backfill packages; BeadLog domain with merge and diff

### Fix

- **sync**: opt-in overlap re-pull so an edit bd's last_sync skips still lands
- **sync**: reproduce bd's end-of-sync GitHub checkpoint skip against real bd
- **sync**: report and optionally commit the rows a tracker pull leaves uncommitted
- **ci**: derive installed-parity vendored packages from the wheel list
- **backfill**: a same-second commit must strictly win the git.commits fold
- **plan**: carry the epic's priority when filing; default an omitted one to P2

### Refactor

- **scripts**: turn the commit-linkage scripts into deprecation shims over git-commits
- **backfill**: port the complexity backfill onto the engine as pass #1

## v0.32.0 (2026-10-30)

### Feat

- **tracker-github**: make the 30-second request timeout configurable via plugins.tracker-github.timeout_seconds
- **tracker-github**: add bh plugin tracker-github status and doctor commands
- **intake**: add intake.external.outbox.labels_enabled, the default-off labels.change gate
- **intake**: build the process TrackerAdapters from the tracker-github plugin and run.github_token_source
- **work**: register the external-intake verbs and cut wire 2.16.0
- **work**: trigger the merge milestone from merge and finish, and add the release body
- **intake**: draft merge and release milestones through the outbox machine
- **config**: add the default-off intake milestone, completion-policy and outbox switches
- **intake**: add the opt-in discovery timer to the host daemon
- **intake**: compose discover in the root with the unregistered verb body
- **config**: add the default-off intake.external.discovery section
- **intake**: discover external issues through the import upsert with a checkpoint
- **plan**: track a bound report from the adopted epic instead of adopting it
- **intake**: compose link and accept --work/--new-work in the root
- **intake**: link many reports to one work bead with delivery:pending
- **intake**: send and reconcile labels.change on owned labels behind its own gate and grant
- **intake**: compose import in the root with a file lock and render the result
- **config**: add the host-owned, default-off intake.external section
- **intake**: import an external issue as an untriaged held report
- **intake**: compose the outbox sender with the flock IntakeLock in the root, off by default
- **intake**: add the supervised comment.create sender behind IntakePort
- **intake**: store the intake.outbox document with the seq re-check
- **work**: refuse to claim a held report and sweep holds in bh doctor
- **intake**: hold bound reports for life with a held create, held close and hold sweep
- **intake**: implement the Sanitizer port over the shared credential scrub
- **intake**: add the outbox domain with DraftKey, the O1 to O19 machine and the leak check
- **intake**: register the delivery and notified report dimensions
- **guard**: classify the intake-hold gate and let no seat approve it
- **intake**: store intake.thread in BdReportStore with the seq re-check
- **intake**: add the tracker-neutral thread model and ThreadService
- **intake**: add BdReportStore over bd and pass the ReportStore contract
- **bd-cli**: add the report routes the intake store needs
- **testing**: add MemoryReportStore and the ReportStore contract cases
- **intake**: add the modules/intake skeleton and move the intake vocabulary behind the state facade

### Fix

- **tracker-github**: settle IssueKey.url owner/repo case in one place
- **tracker-github**: resolve the credential before comment.create spends its WriteGrant
- **operator**: count only blocks, conditional-blocks and waits-for edges as blockers

### Refactor

- **intake**: run bh report and bh escalate through IntakePort

## v0.31.0 (2026-10-27)

### Feat

- **tracker-github**: add the comment.create writer and share one write seam with labels.change
- **tracker-github**: add the labels.change writer for owned labels behind a single-use grant
- **config**: refuse write.labels.enabled with empty owned_prefixes at load
- **tracker-github**: add the GitHub adapter read path over githubkit
- **tracker-github**: add the beadhive-tracker-github package skeleton and beadhive[github] extra
- **tracker**: add informational tracker-adapter readiness rows to hive ready and doctor
- **tracker**: list bound stores with their derived project in tracker status
- **tracker**: compose the tracker.adapter category with R6-R13 refusals and a status renderer
- **config**: tracker-adapter binding schema, plugins and plugin_kernel (bh-w22e8)
- **testing**: add the beadhive.testing.tracker conformance kit
- **tracker**: add the tracker adapter port contracts and paging helpers
- **plugins**: add shared credentials module and one provenance-returning GitHub token chain

### Fix

- **hq**: surface restore-floor refusals on the operator authority read (bh-a0wem)
- **hq**: accept a new frame's epoch-0 stamp provisioning at the restore floor (bh-a0wem)

### Refactor

- **plugins**: one shared host and kernel version constant for discovery (P5)

## v0.30.0 (2026-10-24)

### Feat

- **attest**: carry parent verdicts through a content-judged version-only bump (bh-d21ng)

### Fix

- **attest**: accept the server.json launch pin moving with the version (bh-d21ng)

## v0.29.6 (2026-10-24)

### Fix

- **hive-ready**: internal store check is n/a without an HQ dolt_remote descriptor (bh-8stik)

## v0.29.5 (2026-10-24)

### Fix

- **onboard**: clone the internal store when tracked .beads/ has no database (bh-ky918)

## v0.29.4 (2026-10-23)

### Fix

- **remote**: flag a tracked sync.remote only for an object-store address

## v0.29.3 (2026-10-23)

### Fix

- **remote**: scrub bd's nested sync: remote: form as well as the flat key
- **onboard**: make footprint repair report-only when re-onboarding a furnished hive
- **remote**: keep bd's sync.remote write out of tracked config and git history

## v0.29.2 (2026-10-22)

### Fix

- **fleet**: read release-policy reader versions from the session or signed-beat carrier

## v0.29.1 (2026-10-22)

### Fix

- **fleet**: keep a hive lease across rotations past the bounded upgrade archive

## v0.29.0 (2026-10-22)

### Feat

- **hq**: add release-catalog provision verb and cover verify_dsse
- **fleet**: heartbeat reports the measured release and refuses only outside the policy
- **fleet**: range-aware release eligibility on the session and signed-beat carriers
- **fleet**: optional release_policy in frame grants with a reviewed policy publication
- **hq**: import, verify and revoke signed release catalog entries behind beadhive[release-verify]
- **hq**: add the append-only release catalog table, its INSERT-only grants and a floor exception
- **release**: sign a version-to-measured-digest manifest in the release workflow

### Fix

- **release**: keep the attestation bundle in GitHub's attestation service

## v0.28.4 (2026-10-21)

### Fix

- **hive**: repair descriptor reads and forwarded remote inspection

## v0.28.3 (2026-10-20)

### Fix

- **engine**: hand bd its fsck allowance on passthrough, pull and clone
- **engine**: resolve cwd=None and tolerate unresolvable store when sizing transfer timeout

## v0.28.2 (2026-10-20)

### Feat

- **release**: choose the bump version by cz flags or a checked exact successor
- **fingerprint**: split committed and working scopes so a clone matches its source
- **dolt**: opt-in s3_checksums profile key for Garage multipart reads

## v0.28.1 (2026-10-20)

### Fix

- **engine**: size the bd passthrough timeout for long store transfers
- **backup**: restore server-mode scratch over the Dolt SQL client and drop the partial database on any failure
- **fingerprint**: canonicalise cell values and add Dolt-native hashes so server and embedded reads agree

## v0.28.0 (2026-10-20)

### Feat

- **backup**: attest native backups by isolated restore and add snapshot, list, verify and restore verbs
- **hive**: add snapshot, fingerprint, lock and phase-ledger migration primitives
- **engine**: read, probe, replace and restore Dolt remote and backup registrations

## v0.27.0 (2026-10-19)

### Feat

- **dolt**: deliver fnox credentials to a service-managed shared Dolt server
- **hive**: sync tracker stores with hive remote sync, with a guarded force-with-lease replace
- **dolt**: inject configured remote credentials into the shared sql-server (bh-pphik)

### Fix

- **onboard**: seed the HQ remote with bd init --remote so the code origin's corpus is never read

## v0.26.0 (2026-10-18)

### Feat

- **store**: publish a public projection store to its Git Dolt ref explicitly
- **dolt**: promote the S3-compatible remote provider to implemented
- **daemon**: make the readiness timeout configurable and report a timeout as unknown
- **hive**: project GitHub Issues into the public store, pull-only
- **onboard**: one ordered bootstrap for HQ remotes and partitioned stores
- **config**: nest dolt-remote-descriptor/v1 per store
- **hive**: prove HQ-configured Dolt remotes end to end and publish the runbook
- **onboard**: apply HQ remote policy before Git-origin bootstrap auto-detection
- **hive**: reconcile one hive's Dolt remote from HQ config with dry-run and drift reporting
- **dolt-remote**: resolve S3 capabilities and host credentials without exposing secrets
- **engine**: add scheme-neutral Dolt remote lifecycle operations
- **config**: add fleet-scoped per-hive Dolt remote descriptors
- **hive**: make hub, safety, doctor and publishing store-scope aware
- **work**: route operational workflows exclusively to the internal store
- **hive**: bootstrap managed internal stores before probing origin Dolt refs
- **hive**: introduce an explicit StoreTarget resolution and execution seam
- **config**: add per-repository internal and public store descriptors
- **hive**: declare bd routing explicit at onboard and report drift

### Fix

- **onboard**: keep partitioned HQ-remote bootstraps private and zero-footprint
- **config**: accept git+file:// Dolt remote URLs with an absolute path
- **sync**: honor pull-only contribution policy in bulk hive sync
- **daemon**: refuse a temporary verifier path and name a missing one with its recipe
- **units**: carry HOME and WorkingDirectory and keep operator values on reinstall
- **heartbeat**: skip a session-only beat before any other check can refuse
- **onboard**: declare bd .beads ownership for the HQ clone helpers
- **store**: scope detached-store bd calls to the store root, not the checkout

## v0.25.4 (2026-10-16)

### Fix

- **hq**: require and name the provisioner's UPDATE delegation for frame tables

## v0.25.3 (2026-10-16)

### Fix

- **control-plane**: read the hive-policy binding on the session route and name unreadable bindings
- **hq**: keep restore floors connected across the liveness schema commit
- **cli**: retry a transient HQ config read and let bh bd use the cached snapshot
- **hq**: accept OpenSSH key comments with spaces in SQL admission
- **fleet**: migrate a reviewed legacy inbox to session rows at the next epoch
- **hq**: name missing session inspection instead of masking apply refusals
- **hq**: document runtime read grants and name restore-floor privilege gaps
- **fleet**: cancel an unapplied release preparation back to the admitted release
- **control-plane**: honour operator settings in the frame lifecycle verbs
- **control-plane**: surface and repair a frame grant left on an old config revision
- **control-plane**: explain held past-expiry leases and session-only release refusals

## v0.25.2 (2026-10-15)

### Fix

- **validation**: cap hive broker cpu at the host CPU count and ignore undefined pools
- **validation**: resolve work.validation_broker per hive, host-capped budget

### Perf

- **validation**: give integration its full grant first, with Dolt slots from the grant

## v0.25.1 (2026-10-14)

### Fix

- **validation**: honor project profiles at every gate boundary

## v0.25.0 (2026-10-14)

### Feat

- **hq-storage**: give the in-memory fence peers on one remote and admitted local writes
- **hq-storage**: give PlacementStore an ABSENT expectation and a lookup
- **hq-storage-dolt**: map root's runtime tables and own the runtime statements
- **hq-storage**: add the AtomicRecords multi-record compare-and-set to the port, fake and contract
- **hq-storage**: map the HQ config publication onto the committed hq_config tables
- **hq-storage**: encode the receiver placement carrier and cause in the Dolt adapter
- **hq**: Dolt adapter for the HQ storage port passing the shared contract suite
- **hq**: HQ storage port, in-memory fake with injected clock, and the shared contract suite

### Fix

- **validation**: require the keys model for attested green
- **validation**: fail when the attest catalog key set drifts from the justfile recipes
- **just**: keep the -n bound on its own continuation line in root-composition-native
- **test**: forward the atomic write on the placement Counting double
- **test**: bin slot-holding work first and spread slot-free work over every chunk
- **demo**: vendor the HQ storage packages into the isolated parity install
- **test**: answer the dolt_schemas trigger read in the placement CLI grant double
- **just**: run the full fake-vs-Dolt machine serially with -n 0
- **test**: register root tests for the hq-storage packages in PACKAGE_TESTS
- **test**: restore bh's logging pipeline after every stateful test
- **test**: bind the real monotonic clock in schedule telemetry
- **hq-storage**: commit_bump answers Unknown once the bump may have committed
- **hq-storage-dolt**: publish returns Unknown when the post-commit parent readback fails
- **test**: stop Dolt's detached send-metrics racing the cluster rewind restore
- **test**: skip exiting empty-argv processes in the rewind guard process print
- **test**: run the child pytest runs in test_pytest_with_report from the repo root
- **test**: run the stale-takeover HQ on one lagged plane timeline instead of rewinding the clock
- **test**: drop wall-clock allowlist entries for retired fence spikes and move the spike-merge measurement out of the generated report

### Refactor

- **hq**: fail closed when a Dolt capability cursor reports no result set
- **validation**: keep the broker engine selector out of keys
- **scripts**: read capability closeout objects through one batched git reader
- **scripts**: read capability map objects through one batched git reader and parse each source once
- **validation**: add SlotsEngine, today's host slots behind the broker port
- **validation**: add the beadhive-validation-broker library with the broker port, job model and in-memory fake
- **mcp**: build the operation catalog and MCP registry once per process
- **wire**: run the wire-schema gate in-process through its Reader seam
- **validation**: retire the closure-certification selective_ci machinery
- **validation**: post-land and union merges run the evaluator under the key gate model
- **validation**: on a push-main miss under model keys, run only the absent keys
- **validation**: release attest asks attested_green for the release phase
- **validation**: pass the lifecycle phase through the selective call sites
- **validation**: add work.gate model, profiles and subsets with config validation
- **adopt**: drive the port PlacementStore and drop PlacementAuthority
- **fence**: put fence_audit, fence_orphan, fence_cutover and hive_forward behind the Dolt-only capabilities
- **hq**: migrate runtime, receiver, operator and session onto the HQ storage port
- **fence**: typed HiveFence bump with a grown ReclaimSet replaces FenceData.commit_bump(SQL)
- **hq**: migrate hq_sql_config publication and recovery onto the HQ storage port
- **hq**: migrate hq_sql_placement onto the HQ storage port

### Perf

- **validation**: run a gate's pending attest keys side by side through the local broker
- **validation**: configure execution roots and set each run up inside its one root
- **validation-broker**: place each key run on exactly one bounded execution root
- **validation**: select the broker engine from work.validation_broker, slots by default
- **validation-broker**: local in-process engine with reservation admission and group-aware packing
- **hq**: skip the back-to-back duplicate closing read of an unqualified hive lease read
- **hq**: decide require_eligible against the catalog entry with one authority read
- **hq**: take a Git eligibility read's constituents from its opening authority read
- **test**: skip importing test files a -m selection fully deselects
- **test**: pack the root-composition lane with worksteal like the other Dolt lanes
- **test**: pack worksteal chunks on the stateful lane
- **test**: cut pooled fence-cluster rewind from ~6.9 s to ~0.8 s per test
- **test**: pack worksteal chunks by predicted work and Dolt-slot need

## v0.24.4 (2026-10-11)

### Fix

- **fence**: avoid SQL history join timeouts in writer audits

## v0.24.3 (2026-10-10)

### Fix

- **docs**: wrap local safe pruning guidance
- **wire**: preserve recovery compatibility for safe pruning
- **worktree**: reclaim locally proven safe trees without HQ
- **hq**: restore reviewed session release provisioning
- **cli**: avoid Linux statfs ABI on Darwin release upgrades
- **fleet**: qualify rotated hive ownership from current session evidence

## v0.24.2 (2026-10-10)

### Feat

- **worktree**: HQ-independent fail-closed local-reclaim for partial degradation (bh-o01m6)

## v0.24.1 (2026-10-09)

### Feat

- **mcp**: prepare official registry publication after PyPI

### Fix

- **doctor**: warn when bh state or worktrees live on RAM-backed filesystems or swap is absent (bh-01asp)
- **validation**: bound validation memory in its scope and admit on MemAvailable (bh-jg7fy)
- **work**: reclaim merged worktrees automatically and cap the live count (bh-qbu9t)
- **work**: default worktree root to disk, refuse tmpfs unless opted in (bh-xzsdf)
- **fleet**: accept workstation isolation and execution_hives in the host document (bh-grinf)
- **mcp**: register registry metadata in the root build target
- **readme**: repair package and indexer badges

## v0.24.0 (2026-10-08)

### Feat

- **hq**: fleet default authority mode and open admission - inherit frames follow an operator-set fleet mode; trusted fleets auto-admit joining frames
- **hq**: trusted mode - operator commands publish authority, lifecycle and fleet config without the operator key
- **hq**: trusted frames skip operator signature, expiry and config-head binding but honour authority content
- **hq**: trusted-mode verification policy and the unsigned-record marker shape
- **hq**: bh hq authority rebind re-signs authority against the current config head; renew is a deprecated alias
- **hq**: signed authority no longer expires by default
- **hq**: frame-local hq.authority_mode with BH_HQ_AUTHORITY_MODE override; deprecate BH_HQ_AUTHORITY_ENFORCE

### Refactor

- **hq**: expiry warnings and checks go quiet for non-expiring authority; status and doctor report the mode

## v0.23.1 (2026-10-07)

### Fix

- **hq**: authority status, check, doctor and the publish notice treat a tolerated config head as bound (bh-3h6al)
- **fleet**: M9 eligibility freshness uses exact TIMESTAMPDIFF, not a truncated INTERVAL cutoff (bh-7crof)
- **hq**: an unrelated fleet-config publish no longer fences SQL frames (bh-u67ve)
- **hq**: authority renew hint honours the configured ceiling and durations accept weeks (bh-u4cip)
- **hq**: keep the signed authority expiry across SQL grant, observe, lifecycle and release-upgrade (bh-oywx8)

## v0.23.0 (2026-10-07)

### Feat

- **hive**: hidden bh hive fence orphans|orphan-merge actions in wire release 2.5.0 (bh-4z3oz)
- **doctor**: list unmerged orphan branches per cut-over hive (bh-4z3oz)
- **work**: managed push diverts a superseded frame to frame/<id>/orphan; writer orphan merge in one SQL session (bh-4z3oz)
- **fleet**: spread hive primaries across executors in failover placement; doctor warns when lopsided (bh-zncqo)
- **guard**: lift bh bd dolt push|sync on cut-over hives; refuse break-glass forms (bh-9c9hh)
- **fleet**: per-role, per-hive failover_after and executor floor in HQ data (bh-4biq8)
- **doctor**: report the forward write path — forwarder state, or the primary's watched globals, read-only root and grant conformance (bh-g7dlo)
- **hive**: hidden bh hive forward verb (provision|revoke|check|quiesce|point|stop|status) in wire release 2.5.0 (bh-g7dlo)
- **fleet**: bh's bd runs forward to the current primary; server-mode divert reset kills forwarder sessions first (bh-g7dlo)
- **fleet**: forward write path core — table-scoped forwarder grants with conformance, session quiesce, fail-closed re-point, host.forward config (bh-g7dlo)
- **fleet**: carry the director's placement cause to the adopting frame (bh-16347.6)
- **fleet**: per-incarnation session/evidence rows with data-switched eligibility (bh-owqdg)
- **hq**: publish the hidden hq placement leaf in wire release 2.5.0 (bh-16347.5)
- **hq**: run the director failover loop from the host daemon, opt-in and off by default (bh-16347.5)
- **hq**: hidden bh hq placement verb over the director placement library (bh-16347.5)
- **fence**: configurable semver ranges for the trigger canary's Dolt/bd requirement (bh-vb3yf)
- **hq**: authority CLI flags in wire 2.5.0 (--operator-settings, --max-duration, --min-remaining) (bh-16347.2)
- **fleet**: SQL placement by director credential with fresh receiver-format revisions; observed-window failover observer with gap reset (bh-a94qw)
- **hive**: replica identity provisioning and the cutover runbook (bh-oarxp)
- **doctor**: report the writer fence (fence_audit, 44-trigger count, cutover record) for cut-over hives (bh-oarxp)
- **hive**: hidden, temporary bh hive fence verb in wire release 2.5.0 (bh-oarxp)
- **hive**: per-hive fence cutover, status and rollback, C1-C6 and R1-R5 (bh-oarxp)
- **fence**: product fence + guard module, data-switched adapter, fence_audit (bh-uz46l)
- **guard**: clock-free writer gate on cut-over hives; expiry advisory; retire renew_if_due (bh-12hev)
- **fleet**: failover adopt reclaims the dead frame's beads in the bump commit (bh-4z2rx)
- **work**: bh work backup and bh hive policy verbs in wire release 2.5.0 (bh-cqvj6)
- **work**: rule P — back up work before any work-asserting state write (bh-cqvj6)
- **work**: pairing policy in hive data and per-(bead, frame) backup refs (bh-cqvj6)
- **fleet**: placement-first adopt with idempotent step 2, sentinel bump and dual refs/bh/epoch CAS (bh-4c7p4)

### Fix

- **guard**: refuse bh hive sync --strategy on cut-over hives (bh-16347.10)
- **work**: route pairing policy and abandon bd calls through beadhive-bd-cli routes (bh-16347.8)
- **fleet**: watch dolt_force_transaction_commit, dolt_transaction_commit, read_only and max_connections; drop session-only dolt_allow_commit_conflicts (bh-g7dlo)
- **guard**: keep best-effort liveness renewal on legacy hives (bh-12hev)

### Refactor

- **guard**: fence-data resolver in a leaf port so the write guard need not import adopt (bh-12hev)

## v0.22.8 (2026-10-06)

### Feat

- **hq**: accept signed hive-lease proposals at the epoch fence without a receiver (bh-qv8ig)

### Fix

- **fleet**: keep the signed hive-lease fence reader out of the config import cycle (bh-nyuyy.3)
- **hq**: record a redacted durable rejected result when the SQL receiver refuses a lease proposal (bh-uy398)
- **hq**: classify post-submit lease poll deadline/transport loss as pending ack (bh-ktw0o)

## v0.22.7 (2026-10-06)

### Feat

- **ops**: add read-only Dolt globals watchdog script (bh-ijxif)
- **fleet**: in-tree heartbeat sender with systemd and launchd units (bh-i6ggn)

### Fix

- **fleet**: clear bh-bj8cw full-gate structural findings (bh-bj8cw.4)
- **fleet**: bound the signed-mode inbox with operator-side retention (bh-ce886)
- **fleet**: route heartbeat sender config through heartbeat_report (bh-i6ggn)
- **fleet**: sign cached conformance in the beat; one in-tree heartbeat TTL (bh-i6ggn)
- **sync**: sync_state treats Merged:false, non-null Error or ✗ line as failure (bh-hpzav)

### Refactor

- **fence**: delete unused fenced_push family; move transport lookup to transport_locator (bh-vwbxy)

## v0.22.6 (2026-10-06)

### Feat

- **hq**: add unsupported BH_HQ_AUTHORITY_ENFORCE switch to disable authority enforcement (bh-6pqul)

### Fix

- **hq**: keep hq authority --duration an integer on the wire while accepting 7d/36h (bh-qtnn4)
- **hq**: resolve authority runtime lazily in the fence notice to avoid an import cycle (bh-qtnn4)
- **hq**: operator authority binding via BH_HQ_OPERATOR_SETTINGS for authority and release-upgrade verbs (bh-qtnn4)
- **hq**: surface authority expiry and warn before a lapse fences the fleet (bh-qfvxz)
- **config**: announce when a fleet-config publish unbinds HQ authority
- **hq**: configurable authority duration ceiling, default 7 d, no hard maximum
- **build**: own tests/spikes/bh_jbb6r_soak.py

## v0.22.5 (2026-10-05)

### Fix

- **work**: attribute own merge bubbles and keep closed-bead re-merge a no-op
- **test**: scrub inherited BH_FRAME_HEARTBEAT in the stateful sandbox

## v0.22.4 (2026-10-05)

### Fix

- **beads-client**: give writes their own deadline distinct from the readiness probe
- **arch**: match module paths case-exactly in package import check

## v0.22.3 (2026-10-05)

### Fix

- **fleet**: BH_FRAME_HEARTBEAT=advisory waives stale-heartbeat fencing
- **work**: reconcile already-landed bounced beads before review gating

## v0.22.2 (2026-10-05)

### Fix

- **test**: repair zk710 land-gate failures
- **validation**: run pytest via the current interpreter in the report launcher
- **validation**: run invalidated keys cheapest-first with an evidence precheck and opt-in fail-fast

### Perf

- **test**: re-entrant Dolt slot and raise the default ceiling 4 -> 8
- **validation**: run the architecture-structural-check scripts concurrently
- **config**: memoize pure derivation of identical committed SQL bytes
- **validation**: resolve workspace root from the lane's loaded cfg
- **validation**: drop duplicate architecture-structural-check from stateful-native

## v0.22.1 (2026-10-04)

### Fix

- **work**: resolve the epic container from the parent link, not the dotted id
- **fleet**: support reviewed release rotation for active frames

## v0.22.0 (2026-10-04)

### Feat

- **fleet**: advisory hive-lease expiry and no receiver renewal in signed mode
- **fleet**: verify signed heartbeats at read time in signed liveness mode
- **config**: add hq.sql.liveness receiver|signed switch

### Fix

- **arch**: record cycle snapshot for renew_if_due control-plane catch
- **lint**: move host_cli heartbeat_report import to top block for ruff E402
- **fleet**: route heartbeat_report readiness ping through the bd package boundary
- **arch**: break fleet import cycles back to the recorded snapshot
- **test**: expect reviewed_admission_or_emergency in fleet membership e2e
- **test**: make frame release upgrade parametrization deterministic across xdist workers
- **fleet**: swallow control-plane failures in renew_if_due

## v0.21.3 (2026-10-04)

### Fix

- **fleet**: publish recovery command contracts and receiver regressions
- **fleet**: add scoped expiring operator emergency admission
- **fleet**: rotate pending frame releases through reviewed operator CAS
- **fleet**: document operator frame recovery boundaries
- **fleet**: generate measured frame conformance heartbeats

## v0.21.2 (2026-10-04)

### Fix

- **credentials**: resolve trusted macOS mise fnox installation
- **config**: keep frame enrollment marker in host configuration

## v0.21.1 (2026-10-04)

### Fix

- **hq**: support explicit host-local plaintext SQL bindings

## v0.21.0 (2026-10-04)

### Feat

- **host**: bootstrap SQL frames without an HQ checkout
- **hq**: seed committed Dolt config and verify rollback
- **hq**: complete bound identity validation and SQL continuity
- **config**: enforce declared schemas at HQ publication boundaries
- **config**: add pure HQ document schema validation
- **hq**: support explicit beadyard identity adoption and continuity
- **config**: route fleet consumers through committed SQL revisions
- **hq**: bind portable beadyard identity to signed carriers
- **dispatch**: qualify foreground intake and drain outcomes
- **dispatch**: add foreground process runtime and bounded signal drain
- **hq**: bind shared Dolt config and runtime authority
- **fleet**: enforce frame eligibility and signed hive lease custody
- **hq**: add committed fleet config port and coherent read contract
- **fleet**: enforce protected Git authority and admission bootstrap
- **host**: checkpoint signed heartbeat observations
- **nix**: package bh from uv.lock and gate release channels
- **host**: publish provisioned registration without unrelated HQ changes
- **fleet**: add frame membership to host manifests

### Fix

- **config**: preserve public legacy migration save seam
- **hq**: preserve legacy repair and attest provisioning assets
- **hq**: classify provisioning assets in native validation
- **hq**: keep identity contracts inside config domain
- **config**: preserve safe diagnostics under schema validation
- **hq**: bind live lease acceptance to current identity evidence
- **hq**: guard SQL identity adoption recovery custody
- reuse selected HOST during Git config read
- route HQ Beads status through named CLI read
- **config**: pin selected backend through fleet transactions
- **config**: retain legacy lease policy with selected roster reads
- **config**: preserve legacy cache on SQL host selection
- **validation**: redistribute queued native tests across idle workers
- **fleet**: preserve unbound legacy lease recovery
- **fleet**: preserve lazy publication package diagnostics
- **fleet**: use narrow publication diagnostic helper
- **fleet**: authenticate frame writes through bd passthrough
- **fleet**: prove foreign takeover and invert lease helper dependencies
- **fleet**: preserve denials and qualify hermetic authority tests
- **nix**: relocate Linux Beads ELF into its runtime closure
- **host**: preserve retire API with separate frame lifecycle command
- **nix**: allow TCG boot before VM driver shell timeout
- **nix**: start VM test shell early under TCG
- **nix**: run bh VM acceptance under TCG without KVM
- **frame-bridge**: load enrolled identity and daemon listener config
- **contracts**: apply approved host publication change to v2 draft

### Refactor

- **fleet**: separate authority composition from signed transport

## v0.20.2 (2026-09-30)

### Fix

- **work**: probe validation priority controls
- **work**: make validation niceness idempotent
- **config**: refresh validation priority contracts
- **work**: make validation priority configurable
- **work**: lower validation process priority
- **work**: inspect merge result for operator path collisions
- **work**: exclude unchanged stale branch paths from merge collisions
- **work**: permit safe untracked scratch during landing
- **work**: close container history review gaps
- **work**: guard container refresh at merge boundaries
- **work**: account for nested epic review history
- **work**: reject malformed container refresh before dispatch
- **worktrees**: ignore derived bead JSONL churn
- **gitignore**: retain bd gate lock compatibility rule
- **work**: retain attribution after red shared-main validation
- **work**: preserve review verdicts on merge preconditions
- **validation**: order stateful tests after evidence refresh

## v0.20.1 (2026-09-29)

### Fix

- **host**: isolate supervision diagnostics and child shutdown failures
- **work**: abandon claims with atomic release and guarded stale recovery
- **host**: run supervised Beads in its hive and expose startup failures

## v0.20.0 (2026-09-29)

### Feat

- **work**: reuse attest keys for batch lifecycle
- **validation**: isolate package root composition gates
- **worktrees**: route bead state reads through Beads
- **work**: route bh work next --epic through beadhive-core
- **core**: add the epic-scoped guarded claim to QueueCommands
- **attest**: split beadhive-bd-cli into its own attest key
- **work**: add work.beads.route and fail closed by default when no Beads session opens
- **work**: add the bounded BH_BEADS_ROUTE rollback and cutover contract tests
- **dispatch**: route molecule progress, swarm inspection, dispatch polling, and local-loop state through beadhive-core
- **planning**: file molecules via one Beads BatchApply request
- **work**: wire bh work ready through QueueCommands.list_ready
- **core**: serve assign, claim, resume and abandon from beadhive-core
- **worktrees**: move the safety classifier behind bead-state/claim/merge-evidence ports
- **worktrees**: release Herdr bindings before remove and repair binding gaps
- **herdr**: bind launch through the Herdr workspace.binding with worktree open --path
- **worktrees**: declare worktree.manager slots and select the native manager
- **scripts**: enforce library and plugin package classes in check_package_imports
- **queue**: route bh work schedule through beadhive-core; widen ready API surface
- **work**: select the atomic claim-next route before bh work next's CLI fallback
- **core**: add ready-selection and atomic claim-next queue policy
- **core**: add explicit operation routing table from parity evidence

### Fix

- **release**: enforce Beads floor on Nix channels
- **routing**: record HQ fallback and bh API override
- **work**: verify batch approval provenance
- **work**: bind batch approval to head
- **work**: reject stale batch base proof
- **work**: pin batch attest revisions
- **bd-cli**: close generic route escape
- **validation**: isolate proven manifest to pants profile
- **architecture**: keep bd cli out of worktree cycle
- **validation**: cover bd cli root consumers
- **validation**: ignore stale bytecode in closure discovery
- **validation**: stabilize certification process proof
- **validation**: fail closed on incomplete root composition
- **factory**: classify terminal HQ probes before timeout
- **worktree**: allow container refresh when local main is strictly ahead of origin
- **worktrees**: satisfy the CLI/package boundary contract and refresh the config ledger
- **validation**: attest keys run only the native framework
- **docs**: sync config module evidence with the current importer count
- **planning**: keep beads_v1_3 out of beadhive's top-level import chain
- **packages**: avoid pytest basename collision on beadhive-worktrees boundary test
- **packages**: update parity demo and test-closure registry for beadhive-plugins
- **test**: keep the concurrent-tree regression test off the real evidence dir
- **validation**: scope test-closure evidence to the validated checkout
- **backups**: keep shared-server backups opt-in
- **config**: disable automatic Dolt backups by default

### Refactor

- **bd-cli**: close dispatch route gaps
- **bd-cli**: centralize remaining root routes
- **worktree**: compose the bead-state, claim, and merge-evidence ports at one seam
- **routing**: remove BH_BEADS_ROUTE, work.beads.route is now the sole switch
- **bd-cli**: move the bd argv routes into the beadhive-bd-cli library package
- **worktrees**: route worktree_merge's pure tier logic through beadhive-worktrees
- **worktrees**: move inventory/status/cleanup/prune orchestration into beadhive-worktrees
- **worktrees**: move init rules and lifecycle observers into beadhive-worktrees
- **plan**: retire the planning service layer and its duplicate MoleculeGraph
- **work**: delete the pass-through work lifecycle service layer
- **work**: open every core cohort session at one composition seam
- **worktrees**: retire plugin and orca worktree delegation
- **packages**: scaffold beadhive-worktrees with the pure worktree domain
- **packages**: extract kernel plugin/lifecycle contracts to beadhive-plugins
- **schedule**: isolate the children-fetch route selection for testing
- **work**: retire the FakeBd claim-race simulation now proven for real

## v0.19.0 (2026-09-27)

### Feat

- **validation**: add audited one-shot override
- **validation**: add audited per-hive bypass
- **validation**: emit per-invocation junit reports
- **attest**: add native path key selection
- **work**: serve approve and bounce from beadhive-core
- **core**: add beadhive-core with API-first approve and bounce handlers
- **host**: own one supervised bd serve per hive via bh host beads and the host daemon
- **beads-client**: supervise one loopback bd serve per workspace with a verified resolver
- **wire**: cut v1.5.0 as the supported wire baseline and deprecate v1.0.0-v1.4.0
- **beads-client**: compose verified local and remote sessions
- **beads-client**: pin and generate Beads v1.3 SDK

### Fix

- **packaging**: exclude local uv tools from sdist
- **validation**: preserve fenced test reports
- **test**: keep schedule idempotency run live
- **release**: resolve gate from fleet config
- **validation**: reuse outer check permit
- **packages**: give the Beads client package test a unique basename
- **beads-client**: complete downstream operation routing
- **beads-client**: keep SDK checks inside attested native step

### Refactor

- **validation**: retire checked proof artifacts

### Perf

- **test**: cache contract release per worker

## v0.18.1 (2026-09-26)

### Fix

- **release**: make beadhive-pants an optional extra, not a hard dependency
- **operator**: serve herdr picker and factory snapshot from cached hive summaries

## v0.18.0 (2026-09-25)

### Feat

- **operator**: wire directory-changed dirty signal into the SSE relay
- **frame-bridge**: relay bounded work item reads
- **gates**: separate native and Pants validation
- **native**: run complete core and workspace suites
- **pants**: provide build verification diagnostics
- **pants**: extract impact backend plugin package
- **packages**: enforce public import boundaries
- **plugins**: collect build.impact backends from plugin manifests at bootstrap
- **packages**: scaffold the packages/* uv workspace with shared glob wiring and a template package
- **testing**: add beadhive.testing.impact conformance kit for ImpactBackend
- **cache**: co-locate framework caches
- **validation**: add semantic attest selection policy
- **validation**: trivial-change policy short-circuit for attest keys.
- **validation**: trivial-change policy short-circuit for attest keys

### Fix

- **operator**: serve hive directory from cached per-hive summaries
- **contract**: emit compact byte-bounded snapshots
- **frame-bridge**: bound daemon snapshot projection
- **operator**: emit opaque hive subscription ids
- **validation**: keep Pants artifact proof in Pants profile
- **validation**: expose uv interpreter inside hermetic gate
- **pants**: prove complete package test inventory
- **pants**: defer verifier import for standalone scripts
- **transport**: include manifest CLI in drift gate
- **cli**: tolerate absent package plugins
- **benchmark**: omit caller virtualenv for fixture installs
- **cache**: verify locality materialization correctness
- **test**: restore private Dolt servers after regression
- **benchmark**: distinguish missing Dolt slot telemetry
- **benchmark**: retain output from failed cells
- **benchmark**: parse pytest durations and exclusions
- **benchmark**: stream pytest output to run logs
- **benchmark**: retain logs for incomplete pytest runs
- **integration**: coordinate shared Dolt maintenance
- **integration**: retry shared-server gate contention
- **validation**: reap interrupted hermetic process groups
- **doctor**: distinguish worktree filesystem pressure

### Refactor

- **work**: expose impact resolution to plugins
- **pants**: move tooling behind plugin CLI

### Perf

- **benchmark**: record worker and cache resource evidence
- **test**: reuse Dolt within exclusive slots
- **integration**: reuse isolated Dolt server startup
- **test**: reduce AGF real-bd work
- **test**: expose Dolt slot queue delay

## v0.17.1 (2026-09-21)

### Fix

- **validation**: repair deterministic stateful checks
- **attest**: validate transport evidence semantically
- preserve validation and inventory boundaries
- **runtime**: defer unsupported Codex Dolt grant
- **sync**: size the active Dolt database
- address v0.17.1 batch review
- **runtime**: grant Codex access to local Dolt host
- **worktree**: inventory legacy roots and explain held rows

### Perf

- **sync**: extend integrity checks for large stores
- **validation**: reuse exact-tree key verdicts

## v0.17.0 (2026-09-21)

### Feat

- **attest**: add strict unresolved impact mode
- **validation**: route attest keys by graph category
- **attest**: add reversible disabled key state
- **gate**: run graph-selected attest keys
- **gate**: add Pants impact backend
- **gate**: add receipt-proven key verdict carry
- **gate**: add fail-closed impact resolver port
- **gateway**: add canonical factory read routes
- **gateway**: bridge live operator reads
- **frame-bridge**: add local desktop profile

### Fix

- **test**: bound stateful validation workers
- **plan**: project kickoff state during repair
- **test**: bound live integration workers
- **validation**: break certification evidence cycle
- **validation**: repair E4 integration gates
- **config**: reconcile E4 stateful evidence
- **architecture**: remove E4 import cycle
- **plan**: narrow swarm existence lookup
- **pants**: move sandboxes to managed storage
- **frame**: enforce deterministic toolchain path
- **ci**: make developer checks affected-only
- **attest**: seal aggregate selective verdict
- **push**: break full-gate receipt bootstrap cycle
- **attest**: break architecture receipt bootstrap cycle
- **gate**: verify catalog without tool subprocesses
- **gate**: resolve catalog from repository root
- **gate**: validate catalog through ownership check
- **gate**: preserve direct full-gate wiring
- **hermetic**: expose Pants's own caches to the bubblewrap fence
- **contracts**: verify inherited gateway baseline
- **contracts**: retain published gateway digests
- **gateway**: align canonical read contracts
- **gateway**: keep canonical export append-only
- **frame-bridge**: admit sealed local desktop requests

### Refactor

- **bd**: consolidate bounded invocation seam
- **pants**: route changes from impact receipts

### Perf

- **release**: carry attestations across version bumps
- **plan**: collapse status state reads
- **cli**: bypass command tree for version
- **config**: memoize effective config loads
- **ci**: graduate proven tests to Pants

## v0.16.5 (2026-09-19)

### Fix

- **frame-bridge**: cover pinned Gateway matrix
- **frame-bridge**: harden UDS conformance fixture
- **frame-bridge**: bound conformance socket path
- **frame-bridge**: pin Gateway contract matrix
- **frame-bridge**: certify private Gateway upstream
- **frame-bridge**: make socket custody test portable
- **frame-bridge**: restore Factory service custody
- **frame-bridge**: restore private upstream server

## v0.16.4 (2026-09-16)

### Fix

- **release**: configure live Frame Bridge harness
- **work**: validate safe epic container refreshes

## v0.16.3 (2026-09-14)

### Feat

- **gateway**: serve pinned demo experience
- **gateway**: load pinned experience source

### Fix

- **gateway**: rotate experience epoch on restart
- **daemon**: retain MCP capacity during requests
- **daemon**: defer MCP expiry during requests
- **evidence**: ship transport composition baseline

## v0.16.2 (2026-09-14)

### Fix

- **release**: attest landed handoff tree
- **evidence**: refresh closeout manifest digest
- **test**: configure focused pytest imports
- **pants**: centralize mise launcher resolution
- **pants**: refresh shadow evidence digest
- **test**: preserve repository imports in focused pytest
- **pants**: resolve mise-pinned launcher
- **release**: enforce verification and rollback proofs
- **release**: refresh transport composition proof
- **release**: require signed expected-version tags
- **release**: report fleet push gate remedy
- **release**: refresh proof digests during bump
- **release**: correct environment gate claims
- **release**: publish PEP 740 attestations

## v0.16.1 (2026-09-14)

### Fix

- **pants**: ignore local runtime state

### Refactor

- **tests**: isolate stateful fixture ownership

## v0.16.0 (2026-09-13)

### Feat

- **config**: allow persistent worktree host override
- **validation**: provision certified closure promotion
- **validation**: add fail-closed impact selector
- **telemetry**: adapt runtime surfaces to semantic port
- **contracts**: publish complete official v1 bundle
- **telemetry**: instrument operation and lifecycle seams
- **telemetry**: ratify semantic event envelope v1
- **transport**: prove composition root boundaries
- **transport**: publish catalog projection contracts
- **catalog**: inventory every transport projection
- **runtime**: ship host daemon platform lifecycle
- **telemetry**: instrument daemon lifecycle with bounded export
- **daemon**: generate checked OpenAPI contract
- **daemon**: add supervised lifecycle status
- **daemon**: mount authenticated MCP HTTP
- **daemon**: expose durable activity API
- **daemon**: add durable activity store
- **daemon**: own bounded hive state broker
- **daemon**: serve exact factory directory
- **daemon**: enforce shared network boundary
- **daemon**: enforce scoped bearer authority
- **daemon**: secure singleton host runtime
- **daemon**: define secure v1 contracts
- **backup**: reclaim superseded hive caches
- **worktree**: record terminal dispositions
- **safety**: withhold precious worktrees from prune
- **safety**: detect precious local-only content
- **workspace**: adopt managed workspace root contracts
- **config**: make git_workspace.root external-only; reject it under mode: internal
- **setup**: provision the internal workspace at config init; doctor offers to create it
- **identity**: bh-managed workspace root by default; external mode opt-in
- **config**: compose plugin config fragments
- **config**: extract resolution and persistence ports
- **config**: extract canonical models and schema artifact
- **agents**: implement Herdr lifecycle adapter
- **herdr**: split transport and topology adapter
- **plugins**: migrate built-ins to manifests
- **plugins**: add deterministic discovery kernel
- **lifecycle**: add typed delivery kernel
- **architecture**: enforce import boundaries
- **mcp**: derive server surface from catalog
- **cli**: derive work and plan from catalog
- **catalog**: declare canonical operation surface
- **hive**: add lifecycle JSON contracts
- **schema**: publish versioned wire contracts
- **herdr**: relaunch lost managed generations
- **herdr**: fence managed agent generations
- **herdr**: transport exact launch profiles
- **launch**: compile canonical seat contracts
- **profile**: emit versioned launch receipts
- **herdr**: add exact launch profiles
- **role**: apply core agent launch profiles
- **runtime**: add core agent launch profiles
- **herdr**: project exact Crew topology
- **herdr**: project enhanced sidebar metadata
- **herdr**: project deck companion split intent
- **herdr**: target explicit sessions safely
- **hq**: expose structured status projection
- **herdr**: register external package explicitly
- **herdr**: expose display metadata patches
- **sync**: expose Dolt revision comparison JSON
- **operator**: expose authoritative agent topology facts
- **worktree**: expose bounded JSON inventory
- **hive**: expose structured identity JSON
- **gateway**: serve generated rich read bridge
- **herdr**: add deck view projections
- **operator**: advertise entity actions
- **herdr**: expose correlated live agent roster
- **operator**: add bounded work item reads
- **herdr**: add lifecycle JSON receipts
- **operator**: expose bounded hive summaries
- **gateway**: add deployable dev demo runtime
- **gateway**: stream ordered dev demo events
- **gateway**: authorize dev demo refresh command
- **gateway**: serve redacted development snapshot
- **herdr**: launch agents from one bead id
- **herdr**: configure default agent kind
- **validation**: prove and expose admission outcomes
- **validation**: make submit retries join active runs
- **validation**: coalesce identical in-flight gates
- **validation**: admit all worktree gate executions
- **validation**: add host-wide admission slots
- **work**: expose structured single-bead claim core
- **role**: resolve launch hive from exact bead
- **storage**: enforce private state namespace
- **validation**: migrate legacy validation history
- **validation**: derive verdict index from run manifests
- **validation**: persist per-run artifacts
- **validation**: persist typed run and use records
- **work**: centralize claim records
- **release**: migrate bump gate state
- **storage**: add private path resolvers

### Fix

- **lifecycle**: include closed event history
- **safety**: enforce managed epoch reservations (bh-tfapu)
- **storage**: record real migration schema version (bh-ycmb)
- **bootstrap**: ship host provision answers plan
- **gateway**: advertise generated event capability accurately
- **hub**: preserve identity when rebuilding generated hub
- **test**: isolate Beads global configuration
- **test**: isolate Beads validation servers
- **work**: accept reviewed ancestor boundaries
- **work**: allow top-level epic composition
- **evidence**: correct frame bridge closeout facts
- **evidence**: reconcile active debt identities
- **frame-bridge**: authenticate daemon runtime calls
- **validation**: admit canonical exact-tree receipts
- **validation**: bind receipt to candidate tree
- **closures**: rebind shadow evidence to corrected base
- **closures**: verify production shadow authority
- **closures**: validate shadow evidence bindings
- **telemetry**: contain flush control flow faults
- **daemon**: bound activity publication under contention
- **gateway**: align event cursor contracts
- **gateway**: bind projections to wire contracts
- **cli**: classify daemon telemetry callbacks
- **work**: retain rejected topology provenance
- **work**: preserve buried reversal diagnostics
- **work**: reject canonical reversed composition parents
- **work**: preserve reviewed wrapper prefixes
- **validation**: serialize verdict rebuilds with run publication
- **daemon**: canonicalize Host allowlist admission
- **sse**: enforce live session boundaries
- **auth**: bound credential session callback drain
- **work**: audit root-first epic composition
- **work**: reject zero-delta child replay
- **work**: close topology review gaps
- **work**: preserve reviewed epic topology
- **work**: reattach assembled epic claims
- **worktree**: report stale init rules on reattach
- **worktree**: classify landed batches safe
- **worktree**: bound recovery safety refs
- **work**: reconcile parent and init command handling
- **identity**: scope the legacy-populated guard's managed_repos check to root
- **architecture**: record dynamic facade lookups
- **architecture**: resolve semantic patch targets
- **architecture**: inventory all dynamic test seams
- **schema**: compare catalog data semantically
- **worktree**: ignore repowise workspace links
- **plan**: validate nested epic coordinators
- **herdr**: fail closed before managed launch
- **herdr**: verify planner checkout through git
- **herdr**: fence exact managed launch receipts
- **herdr**: honor generation-tagged lifecycle retries
- **role**: scrub inherited launch receipts
- **role**: propagate launch receipts across backends
- **role**: reject launch flags without seat
- **role**: preflight profiles before workspace claim
- **profile**: fence exact launch result observation
- **profile**: fence Herdr receipt observations
- **herdr**: preserve live agent harness facts
- **herdr**: make spawn receipts lifecycle-accurate
- **herdr**: resolve collapsed batch worktrees
- **demo**: make bd init non-interactive
- **demo**: bound and retry fresh bd init
- **herdr**: bind views to resolved session
- **herdr**: resolve lifecycle session precedence
- **validation**: reap zombie receipt owners
- **herdr**: stabilize deck cursor revisions
- **herdr**: complete presentation row patches
- **herdr**: retain active work and stale attention
- **herdr**: harden safe dispatch correlation
- **operator**: bound deck queue projection
- **herdr**: constrain launch actions by live preflight
- **herdr**: enforce live roster ownership
- **herdr**: preserve bounded projection continuity
- **gateway**: bound development demo projection
- **gateway**: accept Clerk token category header
- **gateway**: adopt suffix development origins
- **gateway**: translate internal event revisions
- **gateway**: restrict service networking to loopback
- **gateway**: make runtime shutdown cancellable
- **gateway**: bound runtime call isolation
- **gateway**: close remote disclosure boundary
- **test**: isolate validation host slots
- **validation**: avoid nested admission deadlock
- **runtime**: reap seats after shutdown timeout
- **runtime**: bound local shutdown cleanup
- **runtime**: close local event loops
- **repowise**: enforce exact launch boundary
- **repowise**: isolate capability probes
- **repowise**: harden command contract
- **repowise**: reconcile supported init contract
- **test**: make xdist hangs diagnosable
- **test**: harden process deadlock guardrails
- **test**: prevent xdist process deadlocks
- **build**: make local overlay portable
- **validation**: preserve active blocker attribution
- **test**: drain concurrent submit outcomes
- **test**: isolate worktree root overrides
- **validation**: share terminal coalesced outcomes
- **test**: cap xdist auto workers
- **work**: preserve concurrent claim winners
- **work**: verify claim ownership after provisioning
- **validation**: fail closed before verify checkout
- **build**: migrate scratch state under private root

### Refactor

- **frame-bridge**: distinguish core bridge from gateway
- **frame-bridge**: replay naming on modular core
- **cli**: derive Typer tree from operation catalog
- **mcp**: compose server from catalog bindings
- **plugins**: resolve built-ins from runtime catalog
- **state**: extract durable read projections
- **planning**: extract molecule application boundary
- **work**: extract lifecycle capability ports
- **worktrees**: establish typed capability boundary
- **hives**: route transports through lifecycle services
- **hives**: establish typed lifecycle boundary
- **config**: migrate consumers to capability settings
- **herdr**: bound compatibility presentation
- **agents**: establish provider-neutral module
- **plugins**: adapt legacy callers to kernel

### Perf

- **validation**: bound manifest lookup metadata probes
- **operator**: index work queue blockers

## v0.15.1 (2026-08-25)

### Fix

- **validation**: keep liveness markers outside checkout

## v0.15.0 (2026-08-25)

### Feat

- **release**: safely undo local-only bumps
- **operator**: add one-command local UI launcher
- **operator**: add authoritative SSE relay
- **operator**: add loopback read API
- **daemon**: add singleton host runtime
- **runtime**: prove qualified live ingress
- **source**: expose exact named-hive descriptors
- **stream**: add correlated public readers
- **stream**: verify operator entity integration
- **stream**: project epic schedules
- **stream**: project gate requests
- **stream**: project core operator entities
- **stream**: add NDJSON CLI
- **stream**: add polling snapshot provider
- **stream**: add backend-neutral state stream port
- **agent-run-summary**: expose host-local dispatch runs
- **agent-run-summary**: add snapshot reader over the per-hive dispatch sink
- **agent-run-summary**: define AgentRunSummary projection contract over dispatch_log.py
- **role**: expose redacted execution plans
- **role**: validate provider-qualified BAML launches
- **runtime**: journal LocalLoop attempts
- **repowise**: wire lifecycle refresh seed and overlay
- **repowise**: seed fresh worktree intelligence
- **repowise**: detect required fork capabilities
- **repowise**: seed indexes during onboarding
- **repowise**: register optional index plugin
- **plugins**: add worktree create observers
- **worktree**: add scheduled prune cadence
- **alerts**: add configurable disk pressure rules
- **worktree**: classify fleet status concurrently
- **doctor**: measure managed worktree disk use
- **alerts**: add normalized steering surface
- **herdr**: verify dispatched prompts reached pane
- **herdr**: add safe attach and reap commands
- **herdr**: list live agents
- **herdr**: add bounded agent watch
- **herdr**: add explicit integration install
- **herdr**: add warm pane spawn
- **herdr**: add status plugin scaffold
- **doctor**: detect and name split-brain Dolt lineage (bh-s9cdk)
- **image**: guard image-vs-release version drift
- **role,work**: surface headless-suitability decision before launch
- **role**: headless dispatch backend selection + suitability refusal
- **role**: --bead/--hive resolve the launch workspace
- **role**: annotate bare bh role listing with backend runnability
- **hitch**: forward --workspace/--task/-d/--role/--explain to hitch up
- **role**: unify bh role <seat> to auto-select native vs. hitch backend

### Fix

- **tests**: isolate pinned bd process detection
- **stream**: reap backend process trees
- **repowise**: backfill editor suppression
- **config**: isolate worktree runtime override
- **plugin**: decode Herdr protocol responses
- **host**: model remote-only hive placement
- **work**: prune safe worktrees after PR land
- **herdr**: correlate dispatch read-back to new turn
- **herdr**: retain wrapper pane claims
- **herdr**: count unnamed pane ownership claims
- **herdr**: fence reap to owned live panes
- **herdr**: fence agent identity parsing
- **herdr**: clean up failed pane spawns
- **worktree**: honor managed Codex grants
- **host**: install the harness plugin during host provision (bh-tx2hp)
- **release**: make await ask the same green question as preview
- **work_next**: stop counting pre-submit failures and never escalate a bead awaiting review
- **demo**: skip ~/.beadhive/wt in the isolation tripwire, not just the retired worktrees/
- **sync**: report actual Dolt engine mode

### Refactor

- **config**: remove facade service import cycles
- **work**: extract merge and refine orchestration
- **work**: extract submission lifecycle boundary
- **work**: extract assignment and dispatch orchestration
- **worktree**: extract inventory and cleanup coordination
- **worktree**: extract verification and git operations
- **config**: group typed domain accessors
- **config**: isolate dotted editing boundary
- **config**: extract path and storage boundaries
- **work**: extract reads metrics guards and intake

## v0.14.0 (2026-08-21)

### Feat

- **runtime**: launch agents with shared model decisions
- **schedule**: route grouped work by maximum complexity
- **routing**: resolve canonical models from live availability
- **migration**: backfill complexity labels safely
- **planning**: compile complexity routing labels
- **routing**: add typed model tier configuration
- **routing**: add versioned complexity classifier
- **checkpoint**: couple measured facts to commands
- **work**: report blocker-correct molecule readiness
- **hitch**: accept codex as a bh plugin hitch up target
- **otel**: attribute developer self-check attempts on the work.check span
- **hive**: surface auto-merge notices from the sync pull leg
- **hive**: unify `bh hive sync` into remotes/peers subcommands

### Fix

- **migration**: exclude merge slot artifacts
- **routing**: keep harness aliases out of decisions
- **checkpoint**: serialize append-only writes
- **passthrough**: close wisp cleanup guard bypasses
- **work**: derive molecule members from parent edges
- **passthrough**: guard destructive wisp cleanup
- **sync**: skip remote-only hives in fleet sync
- keep dolt remote sync out of federation
- **license-gate**: distinguish a network failure from a license verdict
- **work-show**: review resolves the shared batch branch and refuses on 0 commits
- **sync-remote**: surface the underlying dolt push/pull error text
- **hive-sync**: real ahead/behind in --dry-run instead of a broken federation guess
- **hive**: name the pull leg in `sync remotes --dry-run`

## v0.13.0 (2026-08-19)

### Feat

- **fleet**: add shape H for host-global facts, and a pool-safe memo (bh-w49zv, bh-gy7bc)
- **hive-repair**: record dolt_server_database instead of re-deriving it (bh-td8t9)
- **hq**: HQ's Dolt half carries only hq-prefixed beads
- **hub**: make the hub a first-class, prefix-less, per-host derived aggregate
- **hive,claude,codex**: optional global sandbox grant (bh hive init --claude/--codex --global)
- **hive,codex**: project-local Codex sandbox grant (bh hive init --codex)
- **doctor**: add per-section timings to doctor's payload (bh-8nnh7)
- **bench**: add manual read-path benchmark recipe (bh-amq08)
- **doctor,onboard**: gate node_id and beads.role at onboard and in bh doctor
- **hive-repair**: extend hive repair to a three-mode detect/apply/verify skeleton

### Fix

- **doctor**: add seats_checked machine marker to the JSON/MCP payload
- **read-path**: ask the bulk probe only for RECORDED database names (bh-0gvs3)
- **dolt-health**: drop --skip-agents/--skip-hooks from the scratch probe (review)
- **dolt-health**: don't treat bd's non-fatal Warning: line as a failed schema probe
- **doctor**: lock-guard host.py's YAML singleton, correct write-path comment
- **docs**: tag the measurement doc's fenced blocks for markdownlint
- **hub**: hydrate each cache into its own database on the fleet shared server
- **worktree,hive-ready**: refuse Codex-unreachable persistent worktree roots
- **onboard**: pin beads.role reads/writes to ctx.base too, complete the caller sweep
- **doctor,hive-repair**: scope beads.role reads/writes to the target hive, not the runner's cwd
- **doctor,guard**: narrow raw-bd bypass docstring, pin bh-1pg77 regression

### Refactor

- **hive-schema**: keep the probed= seam off refresh(), which has no production caller
- **fleet**: two cross-hive pipeline shapes, five hand-rolled pools onto one (bh-1qxjn)

### Perf

- **doctor**: skip the 7-seat hitch preflight fanout by default, opt in with --seats
- **metadata**: parallelize read_fleet's miss path, attribute the 10.66s cold cost
- **doctor**: retarget molecules stage 2 to shape A (bh-xi0m1)
- **read-path**: reclassify issue_prefix config reads as shape A (bh-a8sox)
- **read-path**: memoize the two re-forked git facts; record the git inventory (bh-z31lc)
- **read-path**: one cross-hive bd sql read for the schema-version probe (bh-0gvs3)
- **doctor**: fan out the molecules section's 11 bd show calls (bh-7fen2)
- **dolt-health**: confirm the cold scratch bd-init cost is unavoidable, trim its scaffolding
- **doctor**: run warnings' 15 bd dolt-status/schema-migrations spawns concurrently
- **doctor**: run prefix_mismatches' 15 bd config-get spawns concurrently
- **doctor**: drop 30 bd config-get spawns; read sync.remote and beads.role directly
- **hitch**: run seat preflights concurrently, 12.7s -> ~2.4s

## v0.12.2 (2026-08-16)

### Fix

- **mcp**: close the serve path's residual lazy imports — hoist two, warm nine
- **mcp**: an absent bd reaches the AGENT, not just the server's stderr
- **release**: stream release-preview's header before it measures

### Refactor

- **justfile**: one _require helper for the four capability probes

## v0.12.1 (2026-08-16)

### Fix

- **mcp**: warm the serve path's deferred imports; add a shell-free `bd create --json`

## v0.12.0 (2026-08-16)

### Feat

- **release**: preview the NEXT version, and probe the verbs the recipes need
- **release**: name the release commands by commitment, add an idempotent attest and a read-only release-preview
- **gate**: run the hive's always-run set before honouring a verdict hit
- **gate**: converge on failures cheaply, then earn the verdict with one clean run
- **gate**: durable per-tree triage store for red and retried runs
- **gate**: reuse a landing-boundary verdict on exact tree match
- **release**: make the attestation the pre-flight proof for the bump, and gate the bump tree in the background
- **gate**: export BH_TEST_REPORT_DIR and ingest JUnit XML
- **gate**: make pre-push a named phase that looks up a verdict, falling back to the full gate on any miss
- **gate**: key the validation ledger on tree hash with an ISO-8601 TTL

### Fix

- **gate**: degrade a FIFO ledger/verify-marker to absent instead of blocking forever
- **build**: replay real-tree DELETIONS into the throwaway worktree
- **metadata**: give each writer its own scratch file so a background reload can't ENOENT the foreground
- **release**: make `just push` refuse a pending bump gate instead of waiting past it
- **cli**: require --gate on `bh hive hook push-main`
- **config**: reject a negative ledger_ttl ISO-8601 duration
- **gate**: reject a future `at`, hoist the per-entry TTL read, thread cfg
- **gate**: flush the tee'd gate per line and make results.json atomic
- **repo**: ignore .repowise/ and .vscode/ in the repo's own .gitignore
- **gate**: derive `work check`'s environment from the tree before validating
- **test**: pin claim's ambient actor fallback in test_claim_supervised_leaves_identity
- **design**: correct always-run set per operator's establish-from-tree ruling
- **design**: correct ADR ledger reader inventory and always-run set per review

## v0.11.5 (2026-08-15)

### Fix

- **demo**: prove the repo .beads write barrier instead of diffing a dir the fence shares
- **worktree**: drop repowise init flags the installed CLI rejects, guard + surface future drift
- **hive_ready**: fail readiness when otel is enabled but the SDK is missing
- **localloop**: set BAML_PROFILE_DIR on every seat spawn

## v0.11.4 (2026-08-13)

### Fix

- **dolt**: read ps unwrapped, or the zombie detector silently finds nothing (bh-hqmcl)
- **gate**: push-main.sh reports 'could not verify' as its own outcome, not as 'did not move' (bh-dt2d9)
- **retire**: an unreadable bead BLOCKS host retire instead of falling out of the risk set (bh-jxeyx)
- **dolt**: report every running dolt server and say which source of truth is authoritative (bh-hqmcl)
- **hq**: bound the cross-hive aggregate read so it cannot leak wedged bd processes (bh-toitp)
- **worktree**: an unreadable bead DB classifies UNKNOWN, not ACTIVE (bh-167s0)
- **gate**: make the push keepalive permanent and report a post-green-gate failure distinctly (bh-53o8f)
- **demo**: name what caused an isolation violation, and prove the tripwire still fires (bh-ik08j)

### Refactor

- **run**: one ps_argv helper owning -eww, after four sites lost the flag (bh-jwwls)

### Perf

- **worktree**: resolve store readability once per hive, not once per worktree (bh-ioub2)

## v0.11.3 (2026-08-13)

### Fix

- **gate**: run every check-all phase inside the fence and restore demo-local-loop (bh-yndxi)
- **hive**: resolve Claude Code's plugin registries through a redirectable seam (bh-nvv66)

## v0.11.2 (2026-08-12)

### Fix

- **test-harness**: read full ps output so the dolt sweep cannot silently find nothing (bh-7wp2y)
- **fence**: bind a linked worktree's gitdir, so git works inside the fence (bh-gsg8x)
- **plan**: plan approve can no longer resolve a nested epic's kickoff gate (bh-76oqv)
- **mcp**: an absent bd is an error on every resource, not an empty result (bh-fzh4h)

## v0.11.1 (2026-08-12)

### Fix

- **mcp**: an absent bd reaches the agent as an error, not a null (bh-8x452)
- **work**: name a missing validation binary instead of failing silently (bh-7m2h9)
- **gate**: close the second-round fence findings (bh-pxoby)
- **work**: close the three code findings from the batch review
- **gate**: make the fence actually block the incident, and stop it leaking (bh-pxoby)
- **doctor**: report a missing bd as a check instead of dying on it (bh-7m2h9)
- **hub**: report bd's real error, not the first brace of its JSON (bh-f8rdk)
- **work**: trust the parent edge, not the dotted-id prefix (bh-89mrf)
- **work**: anchor gate ownership to the whole bead id (bh-1vvdp)

## v0.11.0 (2026-08-12)

### Feat

- **dispatch**: add --dry-run (decide-only) and --seat-binary (no-op harness) to the loop
- **doctor**: dispatch health section — distinguish a dead loop from a lapsed lease (bh-e7r9q.6)
- **host**: bh host dispatch enable|disable|status|logs — the operator never types a unit name (bh-e7r9q.5)
- **host**: supervision backend seam — config key selects systemd/launchd/container (bh-e7r9q.4)
- **runtime**: reap orphaned seats on restart, and prove restart durability
- **demo**: runnable local-tier demo against an asserted-isolated scratch hive
- **work**: bh work loop — run the local tier against one molecule
- **runtime**: the local tier — process-group supervision, CANCEL ladder, poll loop
- **config**: work.dispatch knobs for the local runtime tier
- **coordination**: harden bd gate/merge-slot/heartbeat/reclaim as load-bearing (bh-c6dk.3)
- **bh-c6dk.2**: parse and classify the role-binary contract
- **runtime**: add work.runtime seam — config key + Runtime protocol (bh-c6dk.1)
- **state**: register dispatcher failure dimensions — closed vocabulary, written on failure
- **dispatch**: in-process concurrency + wall-time caps, pure decision core (bh-e7r9q.3)

### Fix

- **test**: make RacyBd's uncontested claim atomic, as bd's really is (bh-39w8n)
- **image**: raise the base to trixie so packed seats can exec, and gate it (bh-m4nn8)
- **work**: make `abandon` prove the release instead of assuming it (bh-0mckw)
- **onboard**: adopt an existing store's prefix instead of the repo name (bh-ezrq9)
- **deps**: declare `ps`, and stop an ExceptionGroup swallowing its cause (bh-x2yy0)
- **dispatch**: ship a seat bundle so a dispatched seat can act (bh-xrg1f)
- **work**: scope `bh work next` to a molecule, and stop the loop claiming outside its epic (bh-sh6yt)
- **dispatch**: rebase dry-run onto bh-4kq1b's worktree fixes, note the lower-bound gap
- **justfile**: quarantine the bh-tfapu host-fence test from the land gate only
- **ci**: make `just hooks` work, and gate the LAND rather than only the push
- **localloop**: provision a worktree for a resume seat instead of dead-ending
- **localloop-int**: provision real per-bead worktrees and derive dispatch labels from state
- **demo**: resync dispatch:cancelled assertion and wire the demo into check-all
- **work**: read the whole ready set in `next`; stream `loop --json` (bh-fruer)
- **dispatch**: read the whole ready set, and back off respawning a halted epic (bh-fruer)
- **dispatch**: report seats in flight, and stop calling epics seats (bh-e7r9q.6)
- **host**: per-instance `installed`, `-n/--limit`, no self-refusing `--all` (bh-e7r9q.5)
- **dispatch**: one closed cause set, real SIGTERM, per-action worktrees (bh-e7r9q.4)
- **work**: file provisioning failures under dispatch, not review (bh-e7r9q.5)
- **log**: guarantee flush-per-record on every stdlib log handler
- **demo**: brief the epic seat, drop the timing races, assert completion
- **bh-c6dk.2**: satisfy lint (StrEnum, line length) and formatting

### Refactor

- **dispatch**: one cap decision core, one spelling, one sentinel (bh-e7r9q.5)
- **runtime**: make the TaskGroup genuinely supervise the pump tasks

## v0.10.0 (2026-08-10)

### Feat

- **work**: server-side seat resolution + refusal for bh work next
- **work**: provision the worktree in bh work next's claim path
- **work**: bh work next — optimistic pick-claim-verify loop with a decline envelope
- **work-next**: deterministic decision core with derived-count loop-breaker
- **publish**: sanctioned single-hive public-snapshot boundary + guard (bh-7jm7v.3)
- **scripts**: idempotent full-history backfill of git.commits (bh-1b0rc.3)
- **work**: record landed commit SHAs onto the bead's git.commits linkage
- **spike**: tightened bead-ID matcher with resolve-backed filtering (bh-rwryq.1)

### Fix

- **work**: move next's refusal exit off typer's usage-code 2 onto 4
- **config**: register `hitch` as a known config section (bh-m1roh)
- **config**: match both mise config spellings in the default trust rule (bh-ggfr)
- **work**: make merge idempotent over an already-landed branch (bh-lvqs)
- **observaloop**: never bake an endpoint for a collector that is not running (bh-nm1tu)
- **observaloop**: report status from the container, not endpoint resolution (bh-eucn3)
- **observaloop**: give the grpc OTLP endpoint an http:// scheme (bh-jdopc)

## v0.9.2 (2026-08-09)

### Fix

- **hub**: never bulk-copy a cache store, and never de-register (bh-4o07n)
- **hub**: refuse to sync rather than silently pay the slow path (bh-l7sm8)
- **hub**: default hub.bulk_sync to ON (bh-l7sm8)
- **hub**: stop paying bd repo sync's per-edge recursive CTE on every refresh (bh-l7sm8)

## v0.9.1 (2026-08-08)

### Fix

- **storage-migrate**: re-point bd's backup after verify, heal already-migrated hives, and cover backup*.json in .gitignore (bh-ypfnu, bh-aef0f)
- **backup**: repoint bd's dangling/mis-pointed backup registration back to root #2 (bh-ypfnu)

## v0.9.0 (2026-08-08)

### Feat

- **backup**: consolidate every backup root under $BH_HOME/backups/ (bh-5009a)

### Fix

- **backup**: count each byte once, and treat HQ as a backed-up store (bh-5009a)
- **storage-migrate**: repoint dolt_database before bootstrap, and attribute mechanism failures honestly (bh-8g6cj, bh-l90xk)

## v0.8.7 (2026-08-08)

### Fix

- **hub**: stop bh's fleet sync from defeating bd's own incremental cache
- **safety**: stop assess_retire asserting/inferring facts a bd-managed clone can't prove

## v0.8.6 (2026-08-08)

### Fix

- **storage-migrate**: gitignore the moved-aside embedded store (bh-xsv3)
- **hub**: activate BEADS_DOLT_SHARED_SERVER=1 on hive/HQ cache bootstrap (bh-hpeye)
- **safety**: stop conflating bd-unreachable with bd's mode-keyless payload
- **storage-migrate**: select bootstrap vs reinit by remote Dolt history (bh-oa225)

## v0.8.5 (2026-08-08)

### Feat

- **doctor**: report a release channel that stopped tracking its release line
- **ci**: promote `stable` forward-only, refusing anything that is not a real release
- **ci**: fast-forward the `latest` channel after a successful publish
- **setup**: a rescue Guide, because 0.1 spells "continue" as recover (bh-0olv9.4, bh-0olv9.5)
- **setup**: guide steps 090-092 — the rung transitions, so the guide covers graduation (bh-0olv9.8)
- **setup**: guide steps 050-080 — config, MCP, plugin, HQ, first hive (bh-0olv9.5)
- **setup**: guide steps 010-040 — preflight, route choice, install, verify (bh-0olv9.4)
- **setup**: `bh setup guide` — export the bundled Guide, hand off, or walk it (bh-0olv9.6)
- **cli**: --json on `bh setup check` and `bh doctor` — one payload, two renderings (bh-0olv9.2)
- **setup**: Guide v0.1 skeleton at src/beadhive/assets/guides/setup/ (bh-0olv9.3)

### Fix

- **hub**: don't block onboard/hq-push on the fleet-wide hub sync (bh-d5jhc.1)
- **setup**: every post-install channel points at `bh setup guide`
- **install**: INSTALL.md configure[] hands off to `bh setup guide`
- **ci**: mirror every channel refusal into the step summary, not just the log
- **ci**: validate the promotion version as a string, not line by line
- **config**: reject out-of-range Literal values on write and load (bh-aidze)
- **migrate-storage**: per-hive shared-server database, and refuse a colliding plan (bh-g5ujg)
- **setup**: widen the label guard past setup/steps, and relabel the rescue clause (bh-0olv9.4)
- **setup**: 09x failure reasons become labels, and two of them recover (bh-0olv9.8)
- **setup**: 060 and 065 recover from a harness gap instead of aborting (bh-0olv9.5)
- **setup**: 040 reads `bh setup check --json`, and its PyPI clause recovers (bh-0olv9.4)
- **setup**: the exported guide keeps its execute bit (bh-0olv9.6)
- **supply-chain**: discover the subcommand path by evidence, not by shape (bh-e27ep)
- **supply-chain**: pass osv-scanner --output, and assert the flag exists (bh-e27ep)

### Refactor

- **migrate-storage**: drop the unused would_migrate field from TargetPlan (bh-g5ujg)

## v0.8.4 (2026-08-06)

### Fix

- **provision**: a gitignored .beads is not an unpublished store (bh-22z70, bh-xonqg, bh-712wt, bh-bj219)

## v0.8.3 (2026-08-06)

### Fix

- **guard**: moving the store needs no lease — the intake tier was hollow (bh-qzoo1)

## v0.8.2 (2026-08-06)

### Fix

- **guard**: filing a bead needs no lease — the intake tier (bh-lkbas)
- **host-lease**: parse expiry with timegm — mktime read every stamp an hour early (bh-nf902)

## v0.8.1 (2026-08-06)

### Fix

- **hosts**: rename the role vocabulary — executor/transient/viewer (bh-7ztwe, bh-6rmpy)
- **install**: INSTALL.md's managed path upgrades an existing bh instead of no-opping (bh-6x5xj)
- **git**: the workspace passthrough supplies GITHUB_TOKEN like provision does (bh-ajnkx)
- **identity**: a keyless agent seat signs with the host's key, not unsigned (bh-y3lp)
- **guard**: refresh a stale cached host lease instead of refusing forever (bh-sks7f)

## v0.8.0 (2026-08-06)

### Feat

- **install**: the three onboarding postures — laptop, legacy upgrade, second host (bh-vmdq)
- **assurance**: scan the image closure with grype (bh-e6uk)
- **assurance**: an image SBOM beside the package SBOM (bh-btry)
- **assurance**: the licence gate reads nix metadata, not a comment block (bh-8b8o.2)
- **image**: nix supplies the toolchain binaries (bh-8b8o.1)
- **work**: work.enforce_signing refuses a merge on ANY unverified commit
- **identity**: a provisioned host can produce an attributable, signed commit
- **run**: ONE launcher constructs the child environment (bh-9qor)
- **bootstrap**: `just local-install` — the native router from checkout to provisioned host
- **ci**: wire the full gate at the main-merge point, and stop it passing vacuously (bh-dfz2)
- **cli**: `bh dep list|show|install|auth` — one surface over the table, `bh harness` becomes an alias
- **host**: `bh host provision --answers <file>` — declarative, no prompts (bh-q160.2)
- **harness**: `bh harness auth <name>` drives the login flow, then re-probes
- **harness**: `bh harness auth` — probe credentials and name the fix (bh-q160.3)
- **deps**: derive the setup probes from the table (bh-hsus.3)
- **bootstrap**: commit flake.lock — the pin the reproducibility claim rests on
- **bootstrap**: flake.nix — the local-install toolchain (bh-q160.12)
- **onboard**: default new hives to bd's shared server, invisibly (bh-areg.7)
- **dolt**: report store-engine liveness in doctor/setup-check/hive-ready (bh-areg.3)
- **hive**: add a Dolt storage-migration verb (bh-areg.4)
- **bootstrap**: clear bd's GH#2455 dirty-config bug on fresh server-mode init
- **guard**: bh bd write verbs respect the host lease bh work already respects (bh-edvs)
- **schema**: track each hive's real bd schema version in HQ (bh-wnly)
- **proof**: make the proof gate a runnable script, not a transcription (bh-pc2a.17)
- **assurance**: bind the image component licence policy (bh-pc2a.21)
- **image**: stop shipping the proprietary harness, install it at runtime (bh-pc2a.36)
- **container**: GH_TOKEN passthrough, and make gh credentials survive a rebuild (bh-pc2a.29)
- **image**: install bh from a local wheel, so the proof gate can verify unreleased behaviour (bh-pc2a.25)
- **container**: wire Codex credentials and the headless auth path (bh-pc2a.7)
- **image**: assert a built image preserves third-party licence notices (bh-pc2a.23)
- **container**: compose wires four role-separated volumes and caps agents
- **setup**: read the image component manifest instead of re-probing
- **image**: bake core + agent image targets from one pinned HCL

### Fix

- **doctor**: derive the upgrade from how bh was installed, not from one hardcoded command (bh-jmw0)
- **host**: bead sync stops reporting hives as synced when it only left them alone (bh-s0wj)
- **bootstrap**: pin the jq/yq the Brewfile already claimed mise pinned (bh-t2ty)
- **credentials**: derive an absent row's remedy from its install route, not from prose (bh-tccp)
- **setup**: a build marker disqualifies a version from being judged a tagged release (bh-1drz)
- **deps**: bump cryptography 49.0.0 -> 50.0.0, dispositioning the advisory (bh-hujz)
- **supply-chain**: the licence gate refuses to answer from a report it cannot read (bh-ymvn)
- **test**: reap the dolt server a test starts, by pidfile instead of a verb that refuses (bh-cbou)
- **log**: diagnostics follow sys.stderr instead of the object configure() first saw (bh-lbcf)
- **work**: a batch member resolves the SHARED worktree, and merge stops dropping members (bh-c3nf)
- **image**: a runtime-installed harness must survive a container recreate (bh-dy4g)
- **sync**: a hive with no peer towns skips its sync instead of failing it
- **sync**: sync every federation peer by name, around bd's origin-dropping enumeration
- **host**: register a hive's federation peer so the sync after bootstrap can run (bh-40uz)
- **bootstrap**: local-install puts the toolchain on PATH, not just in the devShell (bh-ytqc)
- **host**: bootstrap before sync, and stop verify's false green (bh-fxw6, bh-1atj)
- **host**: HQ's workspace.toml is inherited AND wired (bh-9bkj, bh-28ha)
- **bootstrap**: the flake devShell must carry `just` — the entry point needs itself
- **test**: bind an ephemeral dolt port instead of the literal 3399 (bh-dfz2)
- **test**: mint host.yaml in the AGF World and stop swallowing bd's own error (bh-dfz2)
- **role**: codex is refused because it cannot run a seat, not because it is "unknown"
- **deps**: derive harness/role registries from the table, fix the missing-binary guard (bh-hsus.5)
- **deps**: adopt InstallRoute — the table stops describing an install bh no longer performs (bh-hsus.3)
- **harness**: missing_hint() must not route to a command that refuses (bh-hsus.1)
- **harness**: install the native build, not npm — stop shadowing a real install (bh-hsus.1)
- **host**: provision performs the setup check it used to require out of band (bh-1kzc)
- **bootstrap**: mise exec the steps that consume mise-provided tools
- **bootstrap**: the Brewfile stops assuming macOS, and stops installing a runtime (bh-q160.1)
- **fence**: follow the transport repo out to the server, and stop [] meaning three things (bh-areg.6)
- **hive**: drop cleanup_failed_bd_init's runtime self-protection guard
- **onboard,hub**: three-way store-open branch replaces the two-way exists check
- **hub**: stream bd's real error instead of quoting its git-phase success line
- **onboard**: busy dolt-server port fails legibly and cleans up after itself
- **dolt**: probe_endpoint reads the MySQL protocol-version byte at the right offset (bh-areg.3)
- **hq**: back up and restore a non-embedded HQ over the connection
- **supply-chain**: stop license-check gating on CVE findings (bh-1kvq)
- **image**: correct the Dockerfile header, and skip a check we must not satisfy (bh-xoaw)
- **image**: stop core and agent drifting, and stop the symptom misdirecting (bh-pc2a.33)
- **config**: only nudge about missing fleet.yaml when HQ has a remote (bh-pc2a.31)
- **compose**: stop shelling out to a container runtime from inside the image (bh-pc2a.6)
- **image**: image-licenses defaulted to a tag that does not exist
- **container**: pre-create every volume mount point, owned by the agent user
- **image**: configurable runtime user, hold the update pin, correct image-cross docs

### Refactor

- **gitworkspace**: name the config globber, and make the HQ-inheritance claim checkable
- **deps**: auth is a column on the row — harness_auth becomes credentials, PROBES is deleted
- **deps**: git-workspace becomes a required dep, not a plugin (bh-hsus.4)
- **store**: one owner for store paths, and two names that cannot be confused (bh-z9h7)
- **hq**: extract the embedded-store locator into store_locator.py

### Perf

- **test**: the integration harness is parallel-safe now — stop asserting otherwise (bh-c1qp)
- **test**: check-all runs two passes, so only the 34 tests that need serial get it (bh-c1qp)
- **image**: install bh last, so a source change stops discarding the fetch (bh-41tj)

## v0.7.1 (2026-08-02)

### Fix

- **hive**: default hives to bd auto-export, never git-tracked (bh-ug5u)
- **hq**: no verified checkmark on an absent embedded store (bh-kobw)

## v0.7.0 (2026-08-02)

### Feat

- **setup**: warn when bd embeds a dolt without the #4770 pull-hang fix (bh-gnqc)
- **quality**: license gate + CVE signal over uv-exported CycloneDX (bh-zrr0.1 bh-zrr0.2)
- **hive**: pre-push fence is opt-in; onboard installs no hook files
- **hive**: bh hive hook pre-push — the fence as a verb, not a generated script
- **host**: bh host rm + bh host lease, and one teardown verb model
- **cli**: bh backup export|usage|reclaim
- **hq**: auto-prune old pre-push backups after a verified new one
- **backup**: boundary + retention core for the three backup roots
- **work**: warn when validate_cmd looks compile-only and unconfigured (bh-l44i)
- **work**: check seeds the verdict ledger submit reuses from, and clean_checkout announces long runs
- **hq**: bh hq push/status — publish HQ again after init, and report drift
- **host**: bh host remove — gated deregister for orphaned manifests
- **host**: add `bh host retire` — host-scope safety verdict + guarded teardown
- **host**: add `bh host provision` — idempotent new-host adoption
- **hive**: add host-local `bh hive reclaim`
- **hq**: bh hq restore — consume the three levels _take_backup writes
- **hq**: --create makes the HQ remote private and empty when missing
- **hitch**: bh doctor reports which seats this host can actually run
- **plugin**: hitch integration — bh plugin hitch up <target> <profile>
- **packaging**: add [project.urls] to pyproject.toml
- **github**: add bug report / feedback issue template
- **github**: add CODEOWNERS with global maintainer entry
- **guard**: pre-push fence hook + doctor drift check for direct bd use
- **host-cli**: `bh host adopt|release|packup` + lease state in `list` (bh-ytbb.13)
- **host-lease**: opportunistic renewal loop + local cache use (bh-ytbb.11)
- **claim**: ClaimRecord carries host_id + epoch as a fencing token
- **guard**: guard_primary() gating the write verbs on the host lease
- **host-adopt**: two-phase fail-closed adopt — fence first, lease second
- **host-fence**: refs/bh/epoch fence + atomic fenced data push
- **host-lease**: CAS the host lease at refs/bh/lease/<prefix> in HQ
- **host**: bh host CLI group — init, list, show (bh-ytbb.5)
- **hosts**: hosts/<host_id>.yaml manifest schema + read/write/validate API
- **host**: mint a stable ~/.beadhive/host.yaml host_id at config init
- **config**: one-time migration splitting a flat config.yaml into fleet.yaml + host
- **config**: bh config get/set/unset --scope fleet|host, show provenance
- **hq**: add `bh hq clone` — bootstrap a host with no local HQ
- **config**: deep-merge fleet base + host override in config.load()
- **hq**: scaffold HQ layout, wire remote, back up, and push (bh-e0y8.2)
- **config**: define the fleet/host key partition (bh-e0y8.3)
- **config**: add hq.remote key with <owner>/beadhive-hq derivation
- **plan**: declare tag: labels in a molecule spec (bh-0a6g)

### Fix

- **quality**: osv-gate reports a missing scanner as missing, not as bad input
- **tests**: sandbox $GIT_WORKSPACE — the suite was scanning real repos (bh-myp0)
- **hive**: gate `bh hive rm` behind --confirm, with --dry-run and a restore hint
- **doctor**: register backups/ as a known ~/.beadhive layout entry
- **work**: resolve validate_cmd through the justfile instead of guessing (bh-l44i)
- **work**: make `ready`'s truncation impossible to miss (bh-i0p1.2)
- **lint**: shorten 3 lines the format sweep's reflow pushed past E501 (bh-ukzy)
- **merger**: record a merge conflict as routable bd state, not just a transcript
- **work**: close a merged bead/epic/batch as its own assignee, and stop lying about it
- **config**: self-heal a stale un-migrated host config at hive/hq entry points (bh-17eb)
- **config**: unset_value prunes emptied ancestor sections (bh-o9x1)
- **hq**: reconcile the host config when hq clone lands a fleet.yaml
- **guard**: allow publish-only `bd dolt` verbs through the hub write-guard
- **docs**: tag fenced code blocks with a language in slop-bench doc
- **config**: schema describes what bh writes, and a guard keeps it that way
- **hq**: derive hq.remote from host identity, confirm it interactively
- **config**: persist hitch config directories, decoupled from worktrees.ephemeral
- **role**: construct the launched harness's PATH instead of inheriting it
- **contributing**: point CODEOWNERS link to .github/CODEOWNERS
- **docs**: tag bare code fences in the runtime ADRs (MD040)
- **worktree**: honest prune output + self-heal stale admin entries
- **guard**: resolve host_lease/hq_dir locally in guard_primary()'s renewal call
- **host**: replace socket.gethostname() with host_id() at all merge-slot/liveness sites
- **registry**: route fleet-scoped managed_repos writes through save_fleet()
- **engine**: bound dolt state verbs so a wedged remote can't hang the hive
- **work**: deterministically block agent self-approval of type:human gates
- **docs**: add language tag to untagged fenced code block
- **docs**: add language to fenced code block in multi-host-model-adr
- **bd**: resolve relative import sources against real cwd, not None
- **engine**: stop stringifying None cwd in import_jsonl
- **deps**: sync uv.lock to the version bump

### Refactor

- **registry**: add hives(cfg) as the one shared HQ-exclusion helper
- **config**: extract scaffold_home for reuse beyond config init
- **registry**: extract_method on classify, resolve_hive, derive_prefix, docs, repos_sync
- **work_logic**: extract_method on validate_plan + gate helpers
- **onboard**: extract_method on _ensure_derived and _gate
- **cli**: extract_method on _root, archive_prune, config_validate
- **worktree**: extract_method on prune/status/clean_checkout, fix N+1 pid probe
- **work**: extract_method on the 4 brain methods + batch N+1 close/list spawns

### Perf

- **tests**: run the unit suite in parallel; fix the 4 tests that blocked it (bh-z5h3)

## v0.6.0 (2026-07-24)

### Feat

- **sync-remote**: HQ exclusion, fetch=True assessment, parallel pre-assess
- **hive**: bh hive sync — bidirectional federation sync with conflicts-as-data
- **safety**: opt-in fetch= flag maps bd federation status onto DoltRefInfo
- **engine**: federation_status + sync_state on the Engine seam
- **otel**: deferred-start + conflicts-avoided release counters
- **release-order**: advisory merge ordering + release-hold gate RBAC
- **schedule**: start-gate work that would only wait behind higher-priority merges
- **plan**: release-hold gate + submit-time release-hint reconcile
- **conflict-estimator**: ConflictEstimator protocol + file-overlap floor
- **release-order**: stable-versioning scorer + strategy registry
- **labels**: add release: closed dimension + wave: open label
- **config**: release: section + per-hive layered getters
- **cli**: wire the contribution-plane verbs
- **contributor**: add the contributor seat — dossier + outbound editor

### Fix

- **doctor**: count unknown fleet state honestly, never fail-to-green
- **work**: submit defaults to the recorded claim holder, not re-derived identity
- **cli**: don't fire schema-warning/setup-gate on --help or completion
- **worktree**: scrub color-forcing env from clean-checkout validation
- **tests**: seed schema_version in sandboxed config.yaml fixture
- **deps**: sync uv.lock to the version bump

### Refactor

- **guard**: extract publish_refusal decision + public is_contributor

## v0.5.1 (2026-07-23)

### Fix

- **sync-remote**: show recently-touched beads under --verbose for unpushed-dolt hives
- **deps**: sync uv.lock to the version bump

## v0.5.0 (2026-07-23)

### Feat

- **hive**: base contribution branches off upstream, push only to the fork

### Fix

- **safety**: detect embedded/local Dolt engine push state (bh-fl26)
- **deps**: sync uv.lock to the version bump

## v0.4.1 (2026-07-22)

### Fix

- **sync-remote**: match dry-run dolt-push condition to live-run; surface git push stderr
- **deps**: sync uv.lock to the version bump

## v0.4.0 (2026-07-22)

### Feat

- **hive**: add sync-remote --all — guarded fleet-wide push+verify
- **work**: wire Engine push_state/pull_state into assign/submit/claim/resume
- **engine**: extract bd behind an Engine protocol + beads: config
- **safety**: detect unpushed refs/dolt/data alongside branch scan
- **hive**: kind=external onboarding — fork/dual-remote wiring, pull-only upstream rail
- **opencode**: hooks parity — approve-readonly permission rules + bd-steer plugin
- **hive**: OpenCode hive furnishing (--opencode)
- **worktree**: add --preview/--json contract for external orchestrators
- **role**: add harness config + seat-launch seam (claude|opencode)

### Fix

- **hive**: widen ManagedRepoEntry.kind Literal to accept "external"
- **deps**: fold uv.lock sync into the bump recipe
- **deps**: sync uv.lock version to 0.3.3

## v0.3.3 (2026-07-22)

### Fix

- **hive**: add hive repair to reconcile registry/beads-DB prefix drift
- **deps**: sync uv.lock version to 0.3.2

## v0.3.2 (2026-07-21)

### Fix

- **work**: point per-bead submit/check on a batch member at the group procedure
- **work**: accept commitizen 'bump:' subjects in the conventional-history guard
- **work**: claim --group reconciles the scheduler's collapsed groups by synthesizing batch labels
- **work**: collapsed claim provisions the epic container so the batch lands into it, not main
- **work**: first-class bounce verb; reconcile review gates orphaned by raw set-state bounces
- **work**: close the batch review fail-open — group submit opens one gate; merge --group fails closed under review_gate:human
- **work**: review gates carry an explicit bh:review marker so ad-hoc human gates aren't misclassified

## v0.3.1 (2026-07-18)

### Fix

- **work**: close the kickoff swarm bead when its molecule lands (bh-7tno)
- **hive**: share onboard's kind translation so classify|prefix compose (bh-skbo)
- **plan**: verify refuses work children carrying origin:/intake:/kickoff: state labels (bh-l9s8.2)
- **plan**: name the real cause when all children are origin-filtered in verify (bh-l9s8.1)
- **work**: pass --limit 0 to bd gate list so gates past the 50-result window stay visible (bh-pwi2)
- **work**: accept dep-less gh:pr gate in _ensure_pr_gate too (bh-pctz)
- **work**: accept dep-less review gate when bd refuses blocks edge onto an epic (bh-pctz)

## v0.3.0 (2026-07-17)

### BREAKING CHANGE

- --prime is removed from the CLI/MCP/python surfaces, and
the default onboard no longer commits tracked scaffolding (declare with
--furnish or --claude/--agents/--skills). Beads: bh-7yhl.1, bh-7yhl.2.

### Feat

- **config**: stale config → paste-ready agentic-update offer + --fix (bh-5cgm.7)
- **config**: `bh config validate` command over the schema validator (bh-5cgm.5)
- **config**: validate_config() — pydantic errors + ws→bh rename table (bh-5cgm.2)
- **config**: bh config schema dump + did-you-mean on unknown keys (bh-5cgm.4)
- **config**: lightest load-time schema-version staleness warning
- **config**: define BeadhiveConfig pydantic-settings schema + SCHEMA_VERSION=1
- **toolchain**: knowledge-only registry + bh toolchain list/show/exec + MCP surface (bh-d0kb)
- **otel**: bh.work.validation.reused counter for ledger reuse hits (bh-dfx0)
- **worktree**: validation verdict ledger — reuse green clean-checkout verdicts at submit (bh-dfx0)
- **worktree**: mark-landed escape hatch + landing docs (bh-v0wu)
- **work**: PR-merged completion (work land) + squash-aware is_landed (bh-v0wu)
- **work**: PR landing path for work.landing: pr (bh-v0wu)
- **config**: work.landing (local|pr) + work.push_remote settings (bh-v0wu)
- **work**: gates section in work show — kind/status/reason/id (bh-i371)
- **worktree**: verify-flagged init rules + bare-checkout hint (bh-7k1p)
- **plan**: structured missing-acceptance listing + STUB marker semantics (bh-lwdn)
- **escalate**: consent-prompted HQ auto-init, never lose the signal (bh-ufne)
- **cli**: regroup the command surface onto the 6-panel scheme (bh-2l1m.7)
- **cli**: unify flag/param declarations to the ADR conventions (bh-2l1m.5)
- **mcp**: align MCP tool/resource names + add bh hive status (bh-2l1m.3)
- **hive**: rename persisted config keys, bh.hive telemetry, statusline, HQ guard
- **hive**: rename CLI tree, --hive flags, MCP tools/resources, user-facing strings to hive
- **rig**: 'bh rig context --hook-json' — registry-driven AGF steering payload
- **onboard**: zero-footprint onboarding — furnish axis + PRIME.md deprecation

### Fix

- **config**: narrow migrate_home_if_needed's race handling to real sub-cases (bh-2gd1.1)
- **config**: tolerate a concurrent bh migrating the same home dir (bh-2gd1.1)
- **worktree**: record verdicts against the validated checkout HEAD (bh-dfx0)
- **config**: probe-guard the default just-setup init rule (bh-17n4)
- **labels**: per-bead create gate, full-corpus lint, origin:backfill (bh-vfx9)
- **work**: canonical review-gate selector + idempotent submit (bh-c3il)
- **worktree**: per-invocation verify dirs + liveness sweep (bh-nikb)
- **onboard**: remote marketplace fallback, skip-if-installed, non-fatal claude step (bh-9n2f)
- **mcp**: purge ws residue from the MCP surface (bh-2l1m.4)
- **hive**: sweep residual rig prose in justfile + plan.py comment

### Refactor

- **registry**: share one cwd->hive resolver across work/plan/worktree (bh-2l1m.6)
- **hive**: rename internal identifiers, rig*.py modules, and test fixtures to hive

## v0.2.0 (2026-07-15)

### Feat

- **plan**: add 'bh plan repair' + shared kickoff plumbing (bh-u28l)

### Fix

- **plan**: make 'bh plan approve' reconciling and idempotent (bh-75mi)

## v0.1.4 (2026-07-15)

### Fix

- **doctor**: use uv tool install --force in stale-reinstall hint
- **rig**: fully strip bd's fork-protection exclude across bd versions (bh-2w8d)
- **worktree**: surface unregistered repos' worktrees in status/list (bh-ea1i)
- **work**: crash-safe merge-slot release + stale-holder reclaim (bh-62ex)
- **strings**: correct stale ws-era paths, package names, and otel.env echo (bh-bwhq)
- **observaloop**: verify collector preset persisted, warn on silent no-op (bh-0fk9)
- **worktree**: explicit conventional subject for container refresh merge (bh-cgxc)
- **test**: clear BH_DEV so controller-deny test is env-independent (bh-go6i)

## v0.1.3 (2026-07-15)

### Fix

- **doctor**: report per-repo-group auth (identity, signing, insteadOf)
- **orca**: stop _sync_worktree_wiring mis-mapping deep-nested clones

### Refactor

- **plugins**: promote git-workspace to a bh Plugin
- **registry**: migrate triplet consumers to group semantics
- **gitworkspace**: model repo groups as first-class RepoGroup

## v0.1.2 (2026-07-13)

### Fix

- **report**: accept a body via --description and non-TTY stdin (bh-u0qd)
- **report-target**: warn when the self rig is unregistered (bh-pfgx)
- **validate**: aggregate identical unregistered-prefix findings (bh-9iiz)
- **registry**: suggest next steps on 'no rig matching' (bh-xy83)
- **bd**: let --help bypass the label-violation gate (bh-8krs)
- **report**: use the real CLI alias in the filed-report reason (bh-nqyv)
- **registry**: accept flagship bare org-code prefix (bh-sva7)
- **otel**: quiet the per-invocation init log and grpc fork-fd warning (bh-sb9l)
- **worktree**: generalize the index.lock retry to all ws git mutations (bh-i6o7)
- **worktree**: re-point a stale empty child branch on re-assign after container refresh (bh-4wwi)
- **schedule**: never group on a batch label whose group branch already merged (bh-bfoy)
- **work**: attribute submit via --as so the claim-ownership guard is correct (bh-rddl)
- **work**: clear stale review:pending label on approve/merge + backfill (bh-mgo3)
- **work**: derive review_pending_at from the review gate created_at (bh-yocq)
- **work**: submit refuses when submitter no longer holds the claim (bh-rddl)
- **hub**: reconcile removed rigs on sync via bd repo remove (bh-1x5p)
- **hub**: correct stale gitignore comment on sync export ledger (bh-vsf1)
- **cli**: purge stale `ws` from user-facing strings, help text, config template
- **rig**: migrate .claude/agents/*.md and .beads/PRIME.md ws->bh
- **schedule**: topo-sort collapsed leaves before chunking so no chunk deadlocks
- **onboard**: detect forks by resolved host + upstream remote, not the path label
- **onboard**: never configure a beads remote for a repo we cannot push to
- **worktree**: resolve merge container via bd parent-link, not stale id prefix
- **work**: emit Conventional-Commits merge subjects

### Refactor

- **worktree**: shorten a test assertion message under the line limit (bh-4wwi)
- **work**: early-continue in backfill loop to satisfy line length (bh-mgo3)

## v0.1.1 (2026-07-12)

### Fix

- **otel_lgtm**: pass the ~/.ws/.env overlay to otel compose invocations (bh-nf1.2)

### Refactor

- **mcp**: split build_server into a short assembly over register groups (bh-nf1.3)
- **retire**: extract named consent-gate helpers from retire_rig (bh-nf1.4)
- **safety**: one os.walk for _measure_disk_usage (bh-nf1.6)
- **otel**: parametrize the record_mcp tool/resource emitters (bh-nf1.7)
- **work**: move guard helpers to work_logic so work_group drops its work import (bh-nf1.9)
- **work**: dedupe the merge path (bh-nf1.8)
- **bd**: consolidate duplicated bd/state helpers into bd.py (bh-nf1.1)
- **config**: add layered() lookup helper, extract home-migration cluster

## v0.1.0 (2026-07-11)

### Feat

- **release**: add PyPI Trusted Publishing workflow (bh-6iv)
- resolve the bh plugin from its own repo instead of a vendored copy
- **orca**: delegate worktree ops to orca-managed seats
- **orca**: git-workspace-aware project sync
- rename to Beadhive (bh) and prepare the first release
- **plugin**: promote the MCP client to a core dependency
- **coordinator**: batch scheduling — multi-bead work groups
- **plugin**: bundle the MCP server — user-scope, on by default
- **mcp**: MCP resources layer — read-only surface + change signals
- **hub**: sync progress output — banner and per-rig lines
- **hq**: factory HQ store, escalation UX, and report-to protocol
- **fleet**: wave-1 rig adoption
- **onboarding**: wave-1 onboarding readiness
- **plugin**: vend seat agents via a Claude Code plugin
- **coordinator**: tier-aware coordinator with nested workstreams
- **onboarding**: step/check framework with preflight gate
- **worktree**: worktree status and merge-aware safe prune
- **work**: wire dispatch config into the work scheduler
- **coordinator**: collapsed dispatch mode — fewer sessions per epic
- **work**: first-class review-approve verb and epic-sibling fix
- **work**: harden plan/work layering — gated passthrough + reads
- **rig**: safe rig retire with data-loss guardrails
- **fleet**: fleet survey and onboarding triage
- **roles**: role modes — injected role agents and status line
- **control**: superintendent control plane — config and rig verbs
- **metrics**: commit-flow throughput and efficiency metrics
- **observaloop**: OpenTelemetry integration — profiles and dashboards
- **otel**: operational telemetry — metrics and OTLP transport
- **otel**: observability — OpenTelemetry tracing + structlog logging
- **mcp**: FastMCP stdio server — dual CLI + MCP entrypoint
- **review**: interactive merger/reviewer review flow
- **merge**: union merge driver for append-only conflicts
- **work**: two-level molecule integration branch
- **plan**: planning plane — ideation-to-molecule planner
- bootstrap the integration engine — worktrees, work driver, skills

### Fix

- **docs**: drop trailing double blank line in README (markdownlint MD012)
- **tests**: restore bead-id fixtures and tidy the promote message
- **work**: fleet-run robustness — worktree safety and attribution

### Refactor

- **coordinator**: relocate molecule kickoff to integration plane

### Perf

- **doctor**: workspace-metadata cache for doctor and survey
