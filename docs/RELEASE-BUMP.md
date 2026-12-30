# Choosing the version with `just bump`

`just bump` is the local, reversible half of a release (signed release commit, changelog, tag).
It first runs the oracle drift gate (`just check-oracle-drift`): a native-owned operation whose
Python no longer matches its recorded corpus refuses the bump and names the operation (ADR
Decision 9 rule 6). The same recipe then runs the oracle anti-cheat gate
(`tests/harness/oracle_anticheat.py check`, bh-3gbjky), so a tree whose anti-cheat check fails (a
dropped baseline case, an unpinned spawn, an unscanned source) also refuses the bump, naming the
failure, before the release transaction runs.
`just release` stays the one-way step. The version is chosen one of three mutually exclusive ways:

| Form | Meaning |
|---|---|
| `just bump` | Commitizen computes the version from the commits. |
| `just bump --increment PATCH` | Commitizen computes it under your `cz bump` flags. The same flags go to the prediction (`scripts/next-version.sh --get-next`) and to the real `cz bump --changelog --gpg-sign`, so what is predicted is what is cut. |
| `just bump 0.28.2` | An exact version, passed to cz as its manual version. |

A version together with flags is refused. The resolved version and any operator overrides are
printed before anything changes (`cz overrides (operator): --increment PATCH`).
`just bump-preview [flags]` shows the same prediction read-only.

## Releasing from a hive whose main frames push continuously (bh-ox5obz)

A hive in shared integration mode (`work.integration.mode: shared` under the `open` write policy;
the same predicate the shared land uses, failing closed to "not shared") keeps `main` on origin,
pushed by every frame. A release from a stale or diverged local `main` would go out over commits
other frames pushed. So `bh release preflight` (the first step of `just bump`) and `just release`
(just before its push) FETCH `origin/main` first, through the shared land's one remote helper
(`work.push_remote`, never `upstream`), and compare it with the local tip:

| origin/main vs local `main` (before the bump) | Result |
|---|---|
| fetch fails | refuse: origin cannot be verified; nothing is pushed |
| equal | proceed: bump, then ONE `git push --atomic origin main refs/tags/vX.Y.Z` |
| origin ahead (local is an ancestor) | refuse: fast-forward local `main` (`git merge --ff-only origin/main`), re-attest (`just attest`), re-run |
| diverged | refuse: land the local commits through `bh work`, fast-forward, re-run |
| local ahead by non-bump commits | refuse: unpushed landed work must reach origin through the shared land (`bh work merge`) first |
| local ahead by the release's own `bump:` commit only | proceed (a re-run after a failed push) |

If origin moves between the preflight and the push, the atomic push is rejected as
non-fast-forward and NOTHING leaves, neither `main` nor the tag. `scripts/push-main.sh` says so,
never forces and never retries; the bump is still local, so `bh release recover` undoes it, then
fast-forward, re-attest the new tip and bump again. With origin equal to the local tip, the push
carries only the bump/changelog commit and the tag. Attestation is keyed on the exact tree, so a
verdict for the old tip never covers a moved one: after the fast-forward `just attest` runs the
gate again.

`just release ... remote=X` is refused in shared mode when X differs from `work.push_remote`: the
check verified that remote, not X. The preflight check inside `just bump` needs the INSTALLED `bh`
to include this change (an older one skips it, with no error); `just release` always runs the check
from this tree before the push, whatever `bh` is installed.

A hive NOT in shared mode is unchanged: nothing is fetched, and local `main` ahead of origin by
many landed commits is the normal hold-main flow. The `just release` check runs this tree's
`scripts/release_origin_check.py <hive>` (exit 0 clear, 1 refused); it is not a `bh` verb.

## Proving main's tip remotely before the bump (`release-exact`, bh-9booql)

Trust ADR Amendment RX (`docs/design/remote-verdict-trust-adr.md`), step 1 (preflight-only).
Off by default: nothing below happens unless a routed `gh-actions` entry with `dispatch:
main-with-input` lists `release-exact` in its `work.validation_trust` `shadow_at` or `accept_at`.
With it configured nowhere, `bh release attest`, `bh release preflight` and `just bump` behave
exactly as before.

| Step | What runs |
|---|---|
| `just remote-attest` | Main's tip R goes out as a `release-exact` run under the release label `release-<12 hex of R>`, every release key, `gate` or `shadow` by the config; the gate runs are waited on. An accepted key is kept in the attested store, never in the local ledger or a marker. Then every release key still without a proof runs locally, as `just attest` would. Refused, with nothing sent, unless `release-exact` is configured and HEAD is main's tip. |
| `just bump` (preflight) | With `release-exact` in an `accept`-mode entry's `accept_at` and the hive on the local, `relaxed`, unshared land path (R5), a key with no local verdict is satisfied by an accepted `release-exact` attestation of R, re-verified now (TTL, pins and allow-lists re-read). The output names each key's source. A key outside `accept_keys`, an expired TTL or a removed pin refuses and names the key. A commit that is not main's tip reads the local ledger only. |
| `just bump` (bump tree B) | B's own `release-exact` run is fired in the background (evidence only, RX.7). When the column is accepted, B's local gate also moves to the background as a keys-path `attest --if-needed` that carries from R where R has a local verdict and runs every other release key on B. That is new: the old background gate ran the full legacy command. `just release` waits on it as before. |

Under step 1 the pre-push hook, `bh release await`, `bh release preview`, the bump-parent check
and every land stay at the `finish` column and read the local ledger only: the last local check
before publication remains. `remote-attest` is a script for now, not `bh release attest
--remote`, because a new flag changes the published operation catalog. It is not named
`attest-remote`, because every `attest-*` recipe is an attest key.
`scripts/release_attest_remote.py <rev> --no-local` is its shadow-only mode (dispatch and ingest,
no local run). Adding the column to `shadow_at`, the shadow bar (X1-X10), moving it to `accept_at`
and rollback are in the [release-exact runbook](runbooks/release-exact.md).

## When `just bump` fails after it started writing (bh-b7ezr8)

The transaction deletes its tag and resets to the commit it started from. It first looks for work
it did not make: a local change outside the release files (also staged, or marked
assume-unchanged), an edit to a release file after the release commit, such a change that `cz`
took into the release commit, a commit that landed while it ran, or a switch to another branch. If
it finds any, it resets nothing, names them, and prints the git commands that go on without losing
them.

No printed command rewrites a commit that someone else made. When a commit landed, the release
commit is undone with `git revert`: every landed id stays, so open containers stay based on them,
and the next `just bump` computes the same version and changelog again. A rebase would flatten the
`--no-ff` landing commits, or with `--rebase-merges` still change their ids.

Limits:

- An edit to a release file made before the release commit is not told apart from the release's own.
- A release commit is recognised by the new version together with its tag or its `bump:` subject. A
  person's own `bump:` commit that also moves the version would be taken for it.
- Nothing stops a landing while `just bump` runs, or between reading a printed command and pasting
  it. The one that moves the branch refuses if the branch has moved.

## Step 2: the release push reads B's `release-exact` proof (bh-qe5hk5.4)

Trust ADR Amendment RX, RX.6. Its own switch, off by default and separate from step 1:
`release_push: true` on the `work.validation_trust` entry. The config refuses it unless that entry
is in `mode: accept` with `release-exact` in `accept_at` (step 1). Every entry accepting
`release-exact` must set it, or step 2 stays off for the hive. The operator sets it only once the
step 2 bar (RX.8, X8-X10) is met, and accepts RX.9's step 2 residual by doing so: for an accepted
key, no local run happens before `main` and the tag leave the factory.

| Step | What runs under step 2 |
|---|---|
| `just bump` (bump tree B) | B's own `release-exact` run is fired in the background, as under step 1, with a small run record beside its log (pid, host, commit; no verdict). B's local gate does **not** run now. If the remote run cannot start, step 1's background local gate runs instead. |
| `just release` (before the push) | `scripts/release_push_gate.py prepare <tag>` first runs, locally on B, the release keys no release-push entry routes and accepts (the routing entry's `accepts` and the trust rule's `accept_keys`), while B's remote run is still going; it then waits for that run (for what is left of `--timeout`) and reads B's release profile: a key with no local verdict stands on an accepted `release-exact` attestation of B, re-verified now. Any routed key not accepted, red, advisory, expired or unverifiable runs locally on B afterwards (a key the release receipt marks unaffected carries from R where R has a local verdict). A local red outvotes a remote green. Green: it writes the release-push record and the push goes ahead. Still unproven: exit 5, and the release stops before anything leaves. |
| the pre-push hook | Only for a push that carries exactly one tag beside `main` while the release-push record exists: `scripts/release_push_gate.py hook <B> <tag>` re-checks the switch, the record (this B, this tag, this host), that the tag names main's tip, and every attestation, offline. Green skips the local gate; anything else runs it, unchanged. No key runs and nothing remote is asked inside the push. |
| `bh release await` | For main's tip under step 2, also reads B's `release-exact` attestations. |

How the hook tells the release push from an ordinary push is RX.6's open design point. Here it is
both signals: the tag ref on the hook's stdin and the release-push record that only `just
release` writes. The record lives in `<git-common-dir>/bh/release/release-push.json`. It holds no
verdict and no remote result. Remote results are never written to the local ledger. A hive whose
`push-main` profile selects a key its `release` profile does not keeps today's push gate.

**Step 2 off** (the switch absent or false): `prepare` prints nothing and exits 4 and writes no
record, so the release push meets today's local hook. A record left behind from before a rollback
can still bring a tagged push to the hook's step 2 read, which re-checks the switch, finds it off
and falls through to today's local gate. **Rollback** (RX.10): remove `release_push`. A release in
flight then meets the local gate at the push (the hook's miss path), and `bh release await` reads
the local ledger only again. Step 1 stays as configured.

### Timing note: the tail after B's run (bh-34saje)

This is the time from GitHub finishing B's `release-exact` run to the push. The v0.54.0 column
comes from its release log and file times. The "after" column is a dry rehearsal of each read on
the same ledger (about 21,500 run manifests), with no push. Wait lags give the maximum and, in
brackets, the average.

| Step | v0.54.0 | After |
|---|---|---|
| B's background run sees GitHub's result and ingests it | ~38 s (polls up to 60 s apart) | polls up to 15 s apart (7.5 s); ingest unchanged |
| B's background run: closing proof read | ~70 s | 12.4 s |
| `prepare` sees B's process end | up to 10 s | up to 2 s |
| `prepare`: proof read, then the record | ~76 s | 14.1 s |
| `push-main.sh` reads origin before the push | <1 s | <1 s |
| pre-push `bh-fence` | 3.2 s | 3.9 s (unchanged) |
| pre-push `main-gate`: the hook's re-read | 76.7 s | 17.9 s |
| transport, then the ls-remote checks | ~3 s | ~3 s |
| **total** | **~273 s** | **~60-80 s** |

Each of the three proof reads looked up every key's verdict twice. Every lookup parsed every run
manifest again, so each read made 22 full scans. Now each read runs inside one manifest-cache
scope and parses the manifests once, and each script loads the effective config once. The
verdicts are the same. Each read still re-verifies every proof. The hook's re-read stays, because
it is the guard that B is still proven at the push. `prepare`, the hook and B's run each print
how long their read took.

### A run that queues on GitHub, and re-observing it by run id (bh-1ny163)

GitHub can hold a `release-exact` run in its queue for a long time when other validation runs hold
the account's runners. v0.54.1's run waited 37 minutes before its first job started. A queued run
still shows the workflow's name (`validate-dispatch`) as its title. The watcher used to refuse it
after 40 reads as "unobserved", and the release then ran the heavy keys locally.

Now the watcher pins a queued run and waits on it. It still polls at most 15 s apart, but the
wait is bounded by wall-clock time, not a read count: the routing entry's `queue_timeout` (default
`60m`, see [CONFIGURATION.md](CONFIGURATION.md)). The run's `timeout` counts from when it starts.
When the run starts under its own `bh-validate <corr>` title, its keys are ingested as before. A
run that starts under another correlation id is refused as foreign, as before.

If the run is still queued after `queue_timeout`, the watcher gives up and names the run id and
the elapsed time. The run is not cancelled. It is recorded beside R's run log, as
`<hive>/.bh/release/release-exact/release-<12 hex>.left.json`. The record holds the run id,
its route-ledger entry and its keys, and no verdict. A later step picks the run up by its id
instead of dispatching a new run:

| Later step | What it does with a recorded run |
|---|---|
| `just release` (`prepare`, step 2) | After waiting for B's background run, and before the proof read, it re-observes B's recorded runs once each. A run that has completed is checked and ingested like a run it dispatched: its title is proven, its verdicts are fetched, and each key goes through the trust seam at `release-exact`. Only those still without a proof fall back to a local run. |
| `just remote-attest` / `scripts/release_attest_remote.py <rev>` | While R has recorded runs, the remote half re-observes them instead of dispatching a new run. Add `--run-id <id>` to re-observe only that run. This is refused when R records no such run. Add `--no-local` to skip the local half. |

A run that is still not complete stays recorded for the next re-observe. A run that completed, or
that can no longer be adopted (its routing entry gone, its keys out of the release profile), is
dropped from the record. Re-observing reads one poll per run and never waits.

The record is per R, so a new bump commit starts clean. Not done here: running heavy local
fallback keys one at a time on a release. They still run side by side, as before.

### The release lane: B's run is not queued behind this frame's other runs (bh-7yqvzp)

When `just bump` fires B's `release-exact` run it also takes this frame's release lane
(host key `release.lane`, default on; see
[CONFIGURATION.md](CONFIGURATION.md#release-lane)). Until the release push ends, every other remote
validation dispatch from this frame waits at admission, says it waits for the release lane (naming
B), and goes in arrival order when the lane clears; nothing is run locally instead and nothing is
dropped. B's own runs are never held: B's `release-exact` run and B's own local release gate
(`bh release attest`, its routed keys and advisory shadows) go at once. The `just release` push
line ends the lane whether the push succeeds or fails, a refused step 2 ends it,
`bh release recover --apply` ends it, and `scripts/release_lane.py end` ends it by hand. If the
lane's keeper process is gone the lane is stale and is cleared, with a message, by whichever
dispatch reads it next. `scripts/release_lane.py status` shows who holds it.

## The local confirm before the push (bh-wzlj6i) {#local-confirm}

With `finish` accepted from remote results (trust ADR Amendment PE), a key may run on this host
for no tree on its way to `main`. The host key `release.local_confirm_keys` (default empty;
[CONFIGURATION.md](CONFIGURATION.md#release-local-confirm-keys)) makes `just release` run the
listed keys on the release commit B before the push:

- **What is proven.** B itself, the tree that is pushed and tagged. Not its parent R: the version
  bump changes `pyproject.toml`, `Cargo.toml`, the lock files and the changelog, so R's results
  are of another tree. Not proven: the remote environment, or any commit between releases (a
  defect that came and went is not seen).
- **What runs.** A local green of B's tree and the key's command is reused. Everything else
  executes on this host: no carried result, no remote result. The keys run as one gate (side by
  side under `work.validation_broker.engine: local`). Under release-exact step 2 the same gate
  takes the local-only release keys, which `prepare` then reuses.
- **When.** After the bump gate has been awaited and before `_release-origin` and `prepare`, so
  B's `release-exact` run on GitHub goes on meanwhile.
- **`main` must not move.** The tag must still name `main`'s tip after the runs, and again on
  the push line (read only), or the release stops.
- **Refusal.** Red, unfinished, quiet host (`bh host quiesce`) or an unknown key: the release
  stops with nothing pushed, the failing key is named, and B's release lane is ended. An
  interrupt stops the whole process group of the runs; killing the recipe signals them too.
  `just release` again reuses the keys already green on B.
- **The `rust` run after the push** finds this green and does not run `rust` again.
- **The validation bypass** skips it, as it skips every gate.

It is one more local gate per release. Added wall time is estimated, not measured: from this
host's recent runs `stateful` and `rust` take about 12 minutes each (15 slow) and
`root-composition` 6. Run side by side the confirm takes about 12 to 15 minutes, and without
step 2 that is what it adds. Under step 2 the local-only keys share the gate, so it adds less.

## Step 2 without R's proof: `just bump` then `just release` (bh-er64ua)

Under step 2, `just release` already proves every release key of B, the exact tree it publishes,
before anything is pushed. R's proof at the bump preflight then only fails early, and it costs a
second full GitHub round trip per release (`just remote-attest`, about 16 minutes on v0.54.0). The
host key `release.preflight_defers_to_push` (default `false`;
[CONFIGURATION.md](CONFIGURATION.md#release-preflight-defers-to-push)) lets the preflight pass
without it. The key only takes effect when all of these hold:

- the key is `true` in **this host's** config document. Only the host layer is read: a value
  in a fleet document (`fleet.yaml` or the SQL route's) or in a per-hive `release` override is
  ignored, so each frame opts in for its own bump;
- the hive's config accepts `release-exact` and turns on step 2 (`release_push`, RX.6);
- R is the integration branch's tip;
- R's read refused only because release keys have no proof: it gave one line per release key,
  and every failing key has no local verdict and no accepted `release-exact` attestation of R.
  A local current verdict at R that is not green is a measured red, not a missing proof, and
  still refuses. So does a read that gives no per-key lines (an unresolved tree, an empty
  catalog, a disabled catalog key: B's read at `just release` would refuse the same way, only
  later), and a read where every key has a proof but the catalog drift or always-run check
  failed;
- the catalog drift check and the always-run check pass at R. R's read runs them only once
  every key is green, so on this path the preflight runs both itself, exactly as a proven R
  would have them run: the drift check on R's tree, the always-run set in the hive's clone,
  whose HEAD is R at the preflight.

Otherwise the preflight refuses. With the key off, `release-exact` not accepted, or R not the
tip, the output is byte for byte today's. With the key on and step 2 off, or with any refusal
above, it adds one line naming why the key did not apply. R is still read first: a green R
passes with the usual per-key sources, and the origin/main compare (shared integration), the
clean-tree check and the bump-parent check (RX.5) are unchanged.

The step-2 path, with no `just remote-attest`:

| Step | What happens |
|---|---|
| `just bump` | The preflight reads R. When R is not proven, it passes and says so: `→ R <sha> not proven: B's release-exact run and the release push will prove every release key of B before the push`, followed by each key's line. The bump writes B and its local tag, and fires B's own `release-exact` run in the background, as under step 2. B's local gate does not run now. If B's run cannot start, step 1's background local gate runs every key on B instead. The bump-parent relaxation (RX.5) is a config read, so it holds with nothing proven at R: no key carries from R, and every key runs on B. |
| `just release` | `scripts/release_push_gate.py prepare` proves every release key of B, as in the step-2 table above: accepted keys from B's run, every other key locally on B. Green arms the push. |

**When B's run comes back red on a key.** That key has no accepted attestation, so `prepare` runs
it locally on B. If the local run is red too, `prepare` exits 5 with `✗ release push: B <sha> is
not proven (...) — NOTHING WAS PUSHED`, and `just release` stops before `push-main.sh`. Main and
the tag are still local. Undo the bump with `bh release recover` (it measures the remote first),
then `bh release recover --apply`, which restores the pre-bump tip and deletes the local tag. Fix
forward on main, then run `just bump` again.

**Why this changes no trust rule.** Every published tree is still proven exactly: B's
`release-exact` attestations name B's commit and tree, and the rest of B's keys run locally on
B (R1). Nothing carries into `release-exact`: R's proof is not used for B, and nothing from R
becomes a `release-exact` verdict of B (R2). The change removes a check of R, a tree that is
never published. It removes no check of B. `just remote-attest` is still available. It warns
early, and on a host without the key it gives the proof the preflight needs.

The key is read by the `bh` that `just bump` runs (`BH_EXEC`, the installed `bh` by default). A
`bh` older than this change refuses the unknown key when it loads the host config, so set the key
only after the installed `bh` includes this change. Rollback: `bh config unset
release.preflight_defers_to_push --scope host`.

## After the push: one local `rust` run of the release tree (bh-mv65ha)

A release tree is proven on GitHub, and [carries](ATTEST-KEYS.md) read local runs only, so without
a run of its own the first changes after a release run `rust` again. When the push succeeds,
`just release` therefore starts `scripts/release_seed_rust.py`: one background clean-checkout run
of the `rust` key's own command on the release commit. Later changes that do not touch `rust`
carry from it at `check`, `submit` and `merge`; a change that does runs it as before. A refused or
failed push starts nothing, and nothing here can fail the release.

- **Output.** The step prints the process id, the log (under
  `<main checkout>/.bh/release/seed-rust/`) and the command below.
- **Did it work?** From the main checkout,
  `uv run --locked python scripts/release_seed_rust.py status <tag>` says green (exit 0), red, or
  no current result (never started, refused, still running, died, or older than one day: read the
  log).
- **Nothing to do.** It starts no run when the tree already has a local `rust` run (green or
  red), the host is not Linux (a result counts only on the host that ran it), the host is quiet,
  the validation bypass is on, or the hive runs no `rust` attest key.
- **Already bounded.** Like every validation run it has low priority and a memory limit
  (`work.validation_priority`, `work.validation_memory`, both on by default), and its result
  counts for one day (**Age**, below).
- **Limits.** The run takes one host validation slot (`work.validation_slots`), cargo's default of
  four build jobs, and no release or landing lock. A landing that starts meanwhile is not told to
  wait: if it needs `rust` proof it runs `rust` itself, as before this step, beside this run. It
  waits for this run only when it needs a host slot and every slot is held, or when it validates
  the release tree itself (the two share that one run). Either wait is at most the rest of this run.
  Under `work.validation_broker.engine: local` the broker's CPU budget does not count this run.
- **Host runtime switch.** The run shows in `bh host quiesce status`. `bh host runtime switch`
  neither waits for it nor interrupts it. If you wait for the host to be idle first, you wait up
  to the length of one full `rust` run, plus any time it queued for a slot.
- **Red.** Recorded as red and kept in the log; the release stays published. The automatic start
  never reruns a red; to retry one, run `uv run --locked python scripts/release_seed_rust.py run
  <tag>` from the main checkout, in the foreground.
- **Stopping and starting again.** `kill -TERM -<pid>` stops it with no result recorded, as a
  reboot does. Start it again from the main checkout with
  `uv run --locked python scripts/release_seed_rust.py start <tag>`.
- **Age.** A carried result keeps the run's time, so it counts for `work.ledger_ttl` (default one
  day) from this run.

## Exact-version rule

The version must be an immediate successor of the current version (PEP 440, as the repo's
`version_scheme`). No escape hatch: skipping a range is out of scope.

- From a final `X.Y.Z`: the next patch, minor or major, or the first pre-release (`a0`, `b0`,
  `rc0`) of one of those.
- From a pre-release: its base final release, the next number of the same kind, or the first of a
  later kind (`a` then `b` then `rc`).
- Refused, listing the allowed successors: equal or lower versions, skipped versions, malformed or
  non-canonical versions, a `v` prefix, and a version whose local tag already exists.

## Release gates take priority on the validation broker (bh-2kptjs)

Heavy validation work queues on the broker, which admits by priority class (critical path, then
check/submit, then merge/land, then background; [validation broker
ADR](design/validation-broker-adr.md)). Release work is the `critical-path` class, so with other
heavy holders queued a release gate is admitted next, not in arrival order. No new lock was added:
this reuses the broker's `PriorityClass` (`engine: local`; the default slots engine has no classes
and admits first come first served).

- **Automatic.** A gate run in phase `release`, `push-main`, `bump`, `attest` or `release-exact`
  is `critical-path` (the pre-push `push-main` gate and the `bh release` gates use these phases).
  The `just attest`, `just remote-attest` and `just bump` recipes also export
  `BH_VALIDATION_RELEASE=1`, so the attest keys they start inherit the class.
- **A release's finishes and hand-run gates.** Export `BH_VALIDATION_RELEASE=1` (`1`, `true`,
  `yes` or `on`; anything else is ignored) in the session that runs `bh work finish`, `bh release
  attest` or a full suite for the release. The gate's key group (`CheckoutKeyRunner.run_group`, the
  path finish, attest and push-main use) and the native full-suite recipe read it from that
  process's environment, so every gate it starts is lifted, whatever its phase. Unset it afterwards.
  A gate started by another process (a daemon, another shell) does not see your export.
- It only reorders the queue: it never preempts a running holder.

## Refused cz flags

Flags that skip or change the single signed release commit, the changelog, the tag or the
release-files check: `--dry-run`, `--files-only`, `--version-files-only`, `--no-verify`,
`--changelog-to-stdout`, `--get-next`, `--tag-format`, `-h/--help` (also by unambiguous prefix),
and any bare positional (a manual version) among the flags.

## One version for the wheel and the crate

The release commit moves four version carriers together: `pyproject.toml` (the wheel), the Cargo
workspace version in `Cargo.toml` (commitizen `version_files`), `Cargo.lock` (refreshed offline
by the `pre_bump_hooks` script, `cargo update -p beadhive --offline`) and `uv.lock`. The crate
embeds `CARGO_PKG_VERSION` as the payload version it installs and accepts, so it builds from its
own manifest. `scripts/sync-shim-version.py --check` runs in `just architecture-structural-check`
(attest key `architecture-contracts`) and fails if pyproject, Cargo.toml, Cargo.lock or a `v*`
tag on HEAD disagree, or if the wire index `latest` is deprecated, has no catalog, or differs from
the wire release a built crate embeds (`--embedded-wire`).

## Vendored crate inputs and publishing the crate (bh-ajspqt)

`cargo package` / `cargo publish` build from a tarball of `crates/beadhive` alone, but `build.rs`
reads five repo files outside it. They are vendored under `crates/beadhive/vendor/`, and
`build.rs` prefers those copies:

| vendored copy | repo source |
|---|---|
| `vendor/wire/index.json` | `docs/schemas/wire/index.json` |
| `vendor/wire/v<latest>/operation-catalog-v1.json` | `docs/schemas/wire/v<latest>/operation-catalog-v1.json` |
| `vendor/wire/v<latest>/operation-catalog-v1.schema.json` | `docs/schemas/wire/v<latest>/operation-catalog-v1.schema.json` |
| `vendor/native-owned.json` | `tests/oracle/native-owned.json` |
| `vendor/native-audit.ndjson` | `tests/oracle/native-audit.ndjson` |

(The payload version is `CARGO_PKG_VERSION`, and `uv-pin.json` already lives in the crate.)
`scripts/sync-crate-vendor.py --check` runs in `just architecture-structural-check` and fails on a
missing or differing copy, or a stale vendored catalog. **Run `python3 scripts/sync-crate-vendor.py
--sync` and commit the result whenever a wire release lands (it changes `index.json` and
`latest`) or `native-owned.json` or `native-audit.ndjson` changes**; the check tells you when you forgot.

Two forms of the crates.io dry run, neither of which can publish:

- **Local:** `just rust-package` runs the sync check and `cargo package -p beadhive
  --locked`, which also builds the tarball. It works with the repo's `publish = false`.
- **Release workflow:** the `crate-dry-run` job runs on every `v*` tag and every rehearsal, with
  `contents: read`, no registry token and no environment. `cargo publish` refuses `publish = false`
  even with `--dry-run`, so the job first patches its own ephemeral checkout to `publish =
  ["crates-io"]` (a guarded `sed` that fails if the line is absent or the patch did not apply),
  then runs the literal `cargo publish --dry-run -p beadhive --locked --allow-dirty`. It aborts
  before upload. `publish` (PyPI) `needs` it, so a drifted crate blocks the release.

The repo manifest keeps `publish = false`, and the workflow has no real crates.io publish.

**Operator note, 2026-12-03: no crates.io publish until a significant share of the Rust port is
validated.** When that call comes (operator only; `beadhive` is the only crate name), set
`publish = ["crates-io"]` in `crates/beadhive/Cargo.toml` in the release commit and publish with
the operator's credentials (name, ownership and Trusted Publishing: bh-infra-pyb).

## Cargo workspace and artifacts (bh-3f1xw5)

`bh release preview` reads `[project] version` and the Cargo `[workspace.package]` version and
reports both. A mismatch is the one thing the preview refuses (exit 1, after every line is
printed); a tree with no Cargo workspace reports "pyproject only". It also lists the files a
release of that version publishes (ADR A12): the pure wheel, one platform wheel per target
(x86_64 and aarch64 Linux manylinux, aarch64 macOS), the sdist, the standalone shim archives,
their shell installer, the checksum list and one Homebrew bottle per target.
`release_artifacts.expected_artifacts(version)` is that list. `bh release recover` and the
release-metadata carry-forward both treat `Cargo.toml` and `Cargo.lock` as release files, and
the carry-forward only when the bump moved nothing but the version in them.

The changelog is the bump's one content change (bh-5ctrpz). When `CHANGELOG.md` only gained the
release's own section (one block inserted, every older line kept byte for byte, its heading naming
exactly the new version, which no earlier heading named), that section counts as release metadata
and the `docs` key carries from R like every other key. With nothing left to run on B, the
precheck does not run either. Any other changelog edit (a reworded older entry, a hand-written
`Unreleased` section folded in, a second section, a section for another version) is a real
documentation change: `docs` runs on B, as does any key whose selectors name `CHANGELOG.md` itself
on every bump. A doc file beside the release files is not release metadata at all: there is no
receipt and every key runs.

## What the tag builds, and how to rehearse it (bh-lnjw6p)

`.github/workflows/release.yml` builds every family from the tag in one run (ADR A6, A12):

- `build`: `sync-mcp-version.py --check` and `sync-shim-version.py --check`, then the pure
  wheel and the sdist (hatchling, once), `twine check --strict` and the existing smokes.
- `shim-build` on `ubuntu-24.04`, `ubuntu-24.04-arm` and `macos-26`: `dist build` of the Rust
  `bh` (Linux inside `quay.io/pypa/manylinux_2_34_<arch>` pinned by digest, through
  `scripts/manylinux-run.sh`, because a glibc 2.39 host build needs `GLIBC_2.39`), the pure wheel
  repacked into that target's platform wheel (`scripts/platform-wheel.py`), `auditwheel show`
  on Linux, `twine check --strict`, and `scripts/wheel-smoke.py` (`uv tool install` of the
  platform and the pure wheel, parity of the read commands).
- `shim-global`: cargo-dist's `beadhive-installer.sh` and `sha256.sum`, refused unless the
  installer pins every archive and `sha256.sum` names exactly the three archives
  (`source-tarball = false`). `sha256.sum` never lists the installer: a user verifies the
  installer itself with `gh attestation verify beadhive-installer.sh --repo beadhive/beadhive
  --source-ref refs/tags/v<version>`. `shim-smoke` runs that installer on each runner from a
  loopback server, then the standalone `bh` with a `PATH` uv (>= 0.12.1), its payload taken from
  the just-built wheels. The installer puts `bh` in `~/.beadhive/bin` (operator, 2026-12-03);
  `BEADHIVE_INSTALL_DIR=<dir>` overrides it and installs flat, as `<dir>/bh` (no `bin/` below
  it).
- `shim-bottles` repacks each archive into its Homebrew bottle on one Linux runner
  (`scripts/brew-bottle.py`; tags `x86_64_linux`, `arm64_linux`, `arm64_sonoma`, cellar
  `:any_skip_relocation`), and writes the formula data: the version, the bottles' `root_url`
  (this tag's GitHub Release) and hashes, the checksum list, and each archive. `manifest` refuses
  unless `sha256.sum` lists each archive with the hash its bottle was made from.
- `attest-artifacts` gives all thirteen files build provenance (`scripts/release-assets.py check`
  first), and `verify` runs `gh attestation verify --source-ref "$GITHUB_REF"` on each. Users
  verify a release asset with `--source-ref refs/tags/v<version>`, so a rehearsal's
  attestations never pass as a release's.
- `publish` needs all of the above, so a tag ships every family or none; then
  `github-release` (archives, installer, checksum list, bottles: 8 assets), the release-manifest
  `attest` (pure wheel), `mcp-registry`, `homebrew-tap` and `latest`. `homebrew-tap` also needs
  `github-release`, because the formula pours the bottles from it: it dispatches
  `beadhive-release` to `beadhive/homebrew-tap` with the formula data as the payload (read from
  the `shim-bottles` artifact through a file), and the tap's `bump.yml` renders the formula.

**Homebrew notes (bh-3tjsnq).**

- The formula (in `beadhive/homebrew-tap`) pours the STANDALONE shim and declares `depends_on
  "uv"`; the first `bh` of each version installs the payload with brew's uv. Nothing is built or
  bottled in the tap. macOS is arm64 only; `arm64_sonoma` pours on Sonoma and every later
  release, and an older Apple Silicon Mac installs the same binary from the archive.
- The Linux bottles need host glibc 2.34 or newer, the same floor as the archives (built in
  `manylinux_2_34`).
- Users upgrading from the old from-source virtualenv formula (0.16.3) are left with its build
  and runtime dependencies (`python@3.13`, `rust`, `openssl@3`, `libyaml`) as orphans;
  `brew autoremove` clears them.
- Follow-up, not done for speed: a per-runner bottle-POUR smoke in `shim-smoke`. The repack and
  pour were proved locally on bh-3tjsnq (Homebrew 7.0.18, Linux x86_64); how the tap tests and
  lands a bump PR is the tap's process (an operator decision).

**When Homebrew does not get the release (bh-ge7tmv).** A green release run means the bump was
dispatched, not that the formula moved. The `install-matrix` run that follows the release shows it:
its `formula` job waits (default 1200 s) for `Formula/beadhive.rb` to name the tag and goes red
with `homebrew-formula-behind` (or `homebrew-formula-unreadable`), the cause and the bump run, in an
error annotation and the step summary. The brew legs then report `formula-behind` (not `fail`); the
installer and binstall legs, PyPI, the GitHub release and `latest` are not held up. The bump run is
matched to the release by time only (the newest `repository_dispatch` run of the tap's `bump.yml`
created since the release was published). Nothing is re-run automatically:

- pour job got no runner: `gh run rerun <bump-run-id> --repo beadhive/homebrew-tap --failed`, then
  **Re-run failed jobs** on the `install-matrix` run.
- pour test failed: fix the formula or bottle in the tap first, do not just re-run; then re-run the
  failed `install-matrix` jobs.

A manual `install-matrix` dispatch for a tag older than the formula warns
`homebrew-formula-ahead`; its brew legs report `formula-ahead` and do not pass.

**Rehearsal.** A push to a `release-rehearsal/**` branch, or `gh workflow run release.yml --ref
<ref>` (its `rehearsal` input defaults to true), runs every build, attest, verify and smoke job
and publishes nothing: `publish` runs only for a `v*` tag pushed, or dispatched with
`rehearsal=false`, and every publishing job needs it. A rehearsal's attestations are real public
Sigstore entries; the HQ release catalog ignores them (it requires `refs/tags/v<version>` and the
release-manifest predicate).

**When a job after `publish` fails.** Once `publish` is green, PyPI has the files and the version
cannot be uploaded again. If `github-release`, `attest`, `mcp-registry`, `homebrew-tap` or
`latest` fails, fix the cause (a token, a transient API error) and use **Re-run failed jobs** on
that same run (`gh run rerun <run-id> --repo beadhive/beadhive --failed`): the re-run reuses the
run's checked artifacts (kept 7 days) and `publish` is not repeated. Do NOT re-dispatch the
workflow with `rehearsal=false` for the tag: a fresh run rebuilds everything and then fails at
`publish`, because the upload has no skip-existing and PyPI refuses the existing files, so the
jobs after it never run. `github-release` refreshes the assets of an existing release with
`--clobber`; `attest` signs the release manifest again over the same pure wheel.

## After the push: refresh the leg cache's seed (bh-17yfzl)

Once `just release` has pushed the bump commit and its tag, dispatch the seed workflow on `main`
(`gh workflow run validate-seed.yml --ref main`, never with an input): the bump changed
`Cargo.lock`, so the rust legs' cache key changed with it, and a seed built from the pushed `main`
matches every candidate until the next bump. See the
[seed runbook](runbooks/validate-seed.md#operator-runbook-enable-refresh-verify-rollback)
(enable, refresh, verify, rollback, and the validator-digest allow-list step at the tag); a seed
counts for nothing until the operator publishes `seed_identity` and the legs verify it (trust ADR
Amendment LC).

## Promoting `stable` (bh-j7geev)

Release-channels ADR ([release-channels-adr.md](design/release-channels-adr.md)), Decision 1.
`release.yml` moves only `latest`, on every publish. `stable` moves only when the operator runs
`.github/workflows/promote-stable.yml`; nothing promotes it automatically and no agent dispatches
or approves it. An agent may prepare the soak evidence below and ask. That is a rule of the
process, not something GitHub enforces on the branch: the `stable-channel` environment gates the
workflow, and `stable` itself has no ruleset (see
[What the environment does not cover](#what-the-environment-does-not-cover)).

**Before dispatching, the operator checks two things the workflow cannot:**

- [ ] the factory has run the version, or a later one in the same minor line;
- [ ] no open regression bead names it.

**Dispatch** (operator only): `gh workflow run promote-stable.yml --ref main -f version=<X.Y.Z>`,
adding `-f soak_waiver='<reason>'` only to promote before the soak ends. Then approve the
`stable-channel` deployment in GitHub. The run refuses, and moves nothing, at the first check that
fails:

| Step | Refuses |
|---|---|
| environment gate (`scripts/promote-stable.py gate`) | `STABLE_CHANNEL_OPERATOR` unset on the environment; a run not dispatched by that login or not from `main`; an environment whose required reviewer is not that login alone, that lets admins bypass, or that deploys from anything but branch `main`; a run with no approval by that login for `stable-channel` |
| version | anything not `MAJOR.MINOR.PATCH` (a leading `v` is stripped) |
| tag (`promote-stable.py tag`) | no such tag on origin (never released), or a lightweight tag |
| PyPI | not on PyPI, inconclusive, or yanked |
| soak (`promote-stable.py soak`) | no published GitHub release for the tag (missing, draft or pre-release), or `published_at` less than 7 days ago with no `soak_waiver` |
| toolchain | `scripts/check-channel-toolchain.py --channel stable --verify-bh`: bd below 1.3.4 or at 1.4.0 and above, or a tagged Nix `bh` that does not build or report the version |
| fast-forward (`promote-stable.py promote`) | a missing `stable` (it is never created here), or a tag that does not descend from `stable` (a rewind or a fork); the push is never forced, so git also refuses it if `stable` moved since the check |

Re-promoting the version `stable` already names is a no-op, not an error. The step summary is the
audit record: requested version and actor, environment and approver, tag, PyPI, `published_at`,
soak age or waiver reason, toolchain result, previous `stable` and the result. The environment's
deployment history records the approval and its time.

**Rollback is forward.** A bad release on `stable` is answered by a fix release, promoted with a
waiver if it cannot wait. Moving `stable` backwards (deleting and re-creating the branch) is an
operator act out of band, recorded as an amendment to the ADR.

**Rehearsal.** The environment deploys from `main` only, so a change to the workflow is rehearsed
against a scratch repository: `tests/test_promote_stable.py` drives `promote-stable.py` against a
bare scratch origin, and `python3 scripts/promote-stable.py promote --repo <scratch clone> --tag
v<X.Y.Z> --dry-run` runs the fast-forward check against any clone without pushing.

### The `stable-channel` environment (a beadhive/infra setting)

The workflow refuses to promote until this exists exactly as below; GitHub would otherwise
auto-create an unprotected environment of that name on the first dispatch. It is configured in
`beadhive/infra` (bh-infra writes go through the Mac session), not in this repository.

| Setting | Value |
|---|---|
| Repository | `beadhive/beadhive` |
| Environment name | `stable-channel` (the workflow names it in `jobs.promote.environment.name`) |
| Required reviewers | exactly one: the operator's GitHub **user** account; no team, no second user |
| Prevent self-review | **off**: the operator both dispatches and approves, and no one else may approve |
| Wait timer | none (the soak is measured from `published_at` by the workflow) |
| Allow administrators to bypass configured protection rules | **off** (`can_admins_bypass: false`) |
| Deployment branches and tags | selected branches and tags, one rule: branch `main`; no tag rule |
| Environment variable | `STABLE_CHANNEL_OPERATOR` = the operator's GitHub login, set on the environment (not as a repository variable) |
| Environment secrets | none: the job uses only the run's `GITHUB_TOKEN` (`contents: write`, `actions: read`) |
| Custom deployment protection rules | none |

The workflow reads `vars.STABLE_CHANNEL_OPERATOR`, then `GET
/repos/beadhive/beadhive/environments/stable-channel`, its `/deployment-branch-policies`, and
`GET /repos/beadhive/beadhive/actions/runs/<run id>/approvals`, and checks each row above that the
API exposes. In the GitHub Terraform/OpenTofu provider this is a `github_repository_environment`
(`environment = "stable-channel"`, `can_admins_bypass = false`, `prevent_self_review = false`,
`reviewers { users = [<operator user id>] }`, `deployment_branch_policy { protected_branches =
false, custom_branch_policies = true }`), a `github_repository_environment_deployment_policy`
(`branch_pattern = "main"`) and a `github_actions_environment_variable`
(`variable_name = "STABLE_CHANNEL_OPERATOR"`); check the spelling against the provider version
`beadhive/infra` pins. If a dispatch ran before the environment was applied, GitHub has already
created an empty `stable-channel`: import it rather than create it.

### What the environment does not cover

The environment gates the **workflow**, not the **branch**. Today:

- `stable` has **no ruleset** and no branch protection. Any token with `contents: write` (an
  agent's, a personal access token, or another workflow's `GITHUB_TOKEN`) can `git push` `stable`
  directly, including a forced rewind, without running `promote-stable.yml` and without the
  operator's approval. The environment's approval record would show nothing.
- What the workflow guarantees is narrower: a promotion made **through it** was dispatched from
  `main` by the operator, approved by the operator, soaked (or waived in writing), and a
  fast-forward. Its push is not forced, so git refuses a non-fast-forward of the `stable` origin
  advertises at push time and the update fails if `stable` moved in between; origin applies no
  fast-forward rule of its own.

**Open operator decision (not specified here):** whether to add a ruleset on `stable` that
restricts updates, deletions and force pushes, with the only bypass an app whose key is an
environment secret of `stable-channel`, so that only an approved run of this workflow could move
the branch. Until that is decided and applied in `beadhive/infra`, a direct push to `stable` is
possible, and the environment's deployment history is the audit trail only for promotions made
through the workflow.

### Checking the applied environment

To check the applied environment without dispatching anything, feed the gate the live answers and
a stand-in approval:

```sh
gh api repos/beadhive/beadhive/environments/stable-channel > env.json
gh api repos/beadhive/beadhive/environments/stable-channel/deployment-branch-policies > policies.json
printf '[{"state":"approved","environments":[{"name":"stable-channel"}],"user":{"login":"%s"}}]' \
  "$OPERATOR_LOGIN" > approvals.json
python3 scripts/promote-stable.py gate --environment-json env.json \
  --branch-policies-json policies.json --approvals-json approvals.json \
  --operator "$OPERATOR_LOGIN" --actor "$OPERATOR_LOGIN" --ref refs/heads/main
```
