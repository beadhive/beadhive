# Upgrading `bh`

Narrative upgrade notes for releases that change the shape of a user's on-disk state or CLI
surface — what you must run, what's safe to delete, and what must never be copied between
machines. For the mechanical per-commit list, see [CHANGELOG.md](../CHANGELOG.md); this file
exists for the releases where "read the changelog" isn't enough to act on.

## Install support statement

Which install paths are supported, and which targets are proven. The README, the onboarding guide
and the setup Guide say the same.

- **Default, supported: the release Rust `bh`**, by the attested installer script, Homebrew
  (`beadhive/tap/beadhive`) or cargo binstall. Validated targets, from the install matrix
  ([bh-62jgil](spikes/bh-62jgil-install-matrix.md), run 50202738215 on v0.51.0, all nine legs
  green): x86_64 Linux, aarch64 Linux and aarch64 macOS, on all three routes. No other target is
  claimed, and Intel macOS is not supported. The matrix's `workflow_dispatch` and `workflow_run`
  triggers have not yet been exercised by a real run (only its `push` rehearsal). To upgrade,
  run the same route again for the new release; these routes install no `bd`, so keep your own at
  1.3.4 or newer.
- **Second supported path: the Nix flake**, which also installs and pins the toolchain. The channel
  commands are `nix profile add github:beadhive/beadhive/stable#stable` and `nix profile add
  github:beadhive/beadhive/latest#latest`; `bh --version --json` prints the channel
  (`release_channel`). Each ships its own bd (the cutover pin, `bh-evydg6`): `stable` bd 1.3.4,
  `latest` bd 1.4.2 from v0.54.16 (1.4.0 from the cutover release until then). `#default` is the
  toolchain only, on bd 1.3.x. See the [release channels ADR](design/release-channels-adr.md). The
  install matrix does not cover it. To upgrade, run `nix profile list` to find the entry's name (a
  channel bundle added with the commands above is `stable` or `latest`; the toolchain-only
  `#default` is `beadhive`), then `nix profile upgrade <name>`. Running `nix profile add` again is
  not an upgrade: it warns that the entry is already added, exits 0 and keeps the old version. A
  name that matches no entry also exits 0, with a warning, so check `bh --version`. An entry added
  from a release tag or an exact commit does not move: `nix profile remove <name>`, then add the new
  ref.
- **A long-running host (daemon, frame) upgrades through the release pointer**, not by
  reinstalling. After `bh host runtime adopt` (the one step that needs root, on a system unit) the
  upgrade is `bh host runtime stage <version>`, `bh host runtime switch <version>` and
  `bh host runtime confirm`, with no sudo; an unconfirmed switch rolls back with
  `bh host runtime rollback`. A frame switches only in a declared rollout. See
  [Bootstrap a host](HOST-RUNTIME.md#bootstrap-a-host) and the
  [adopt runbook](runbooks/adopt-release-pointer.md); the factory adopted on 2026-12-21.
- **`uv tool install`, pipx and pip are no longer an install path.** STRONGLY recommended: move
  off immediately, following [Ad-hoc PyPI](#ad-hoc-pypi--the-managed-path-any-version). The
  `beadhive` package stays on PyPI (the native `bh` downloads its payload from it), and `uv`
  itself stays.

## Moving off uv tool, pipx or pip

**STRONGLY recommended: move off immediately.** `uv tool install`, pipx and pip are
**no longer the path forward** for installing `bh`. Upgrading that copy is not the fix; switch.

1. **Install natively first**, by Homebrew (`brew install beadhive/tap/beadhive`), the attested
   installer script or cargo binstall. The second choice is the Nix flake
   (`nix profile add github:beadhive/beadhive/latest#latest`, or `stable#stable`).
2. **Keep MCP working.** The Claude Code plugin and OpenCode run `bh-mcp`. Homebrew and the flake
   ship it; the installer script and cargo binstall ship only `bh`, so add the link (the one
   binary answers to both names): `ln -sf bh ~/.beadhive/bin/bh-mcp` (cargo binstall:
   `ln -sf bh ~/.cargo/bin/bh-mcp`).
3. **Never `uv tool uninstall` on a host that has adopted the release pointer.** This holds even
   when nothing uses the old copy and the grep below is empty: uv deletes whatever now sits at its
   recorded entry points, so it removes the release-pointer links `~/.local/bin/bh`, `bh-mcp` and
   `bh-host-daemon`. The host has adopted if `ls -l ~/.local/bin/bh*` shows links into
   `.beadhive` (or your `BH_HOME`), or `bh host runtime status` names a `current` release.
4. **Do NOT uninstall the old copy yet** either if any of these applies:
   - this host runs a daemon or a frame, or has any beadhive unit, and a unit, drop-in or link
     still depends on the old copy (Frame Bridge and dolt `ExecStartPre` can still run the uv
     environment's python). Check with
     `grep -rn 'uv/tools/beadhive' /etc/systemd/system ~/.config/systemd/user`
     (macOS: `~/Library/LaunchAgents`);
   - you use the `github` or `xtdb` extra, or plugin packages added with `--with`. There is no
     native or flake replacement for those yet.
5. **Otherwise remove the old copy** so it does not shadow the new one on `PATH`: whichever of
   `uv tool uninstall beadhive`, `pipx uninstall beadhive` or `pip uninstall beadhive` matches.
   Then open a new shell and check `bh --version` and `bh doctor`.

**Keep `uv` itself.** The native `bh` uses `uv` to fetch its Python payload; only the
`uv tool` copy of `beadhive` goes. The `beadhive` package also stays on PyPI, because that is
where the payload comes from. The Nix flake carries the `otel` and `release-verify` extras, and a
release-pointer host adds one with `bh host runtime stage <version> --extra <name>`.

## Long-running hosts

This applies only to a machine that runs a daemon or a frame. A workstation does not need it.

A long-running host takes a native install route once and then upgrades through the release
pointer, never by reinstalling. On a non-frame host run `bh host runtime adopt` once (it may
require `--allow-unverified-launcher`), then upgrade with `bh host runtime stage`, `switch` and
`confirm`. A frame refuses that flag and switches only in a declared rollout; follow the
[adopt runbook](runbooks/adopt-release-pointer.md). See
[Bootstrap a host](HOST-RUNTIME.md#bootstrap-a-host).

A long-running host's HQ server stays on Dolt 2.3.5 for now: see
[the supported Dolt version](DOLT.md#supported-dolt-version).

## `bh escalate` without an HQ no longer asks for one

On a machine that never had an HQ, only the text and the prompt changed. `bh escalate` used to
tell you to run `bh hq init` and offered it on a terminal. Now it says nothing was filed, names
the `bh report` command for the current hive and says to carry on. It still exits 1. Hosts that
have or had an HQ are unchanged. See [`bh escalate` without an HQ](HQ.md#escalate-without-hq).

## `bh hq init` is local unless you ask for a remote

One machine needs no HQ, so nothing sets one up or points you at one on its own.

- **If you relied on the derived name:** `bh hq init` used to wire `<your gh login>/beadhive-hq`
  when `hq.remote` was unset, without asking when there was no terminal. It now creates a local HQ
  and stops.
- **A host whose HQ already has a remote sees no change.**
- **To add the remote:** `bh config set hq.remote <owner>/<repo>` then `bh hq init`, or
  `bh hq init --create` to create a private one. Set this before an unattended setup that expects
  a remote.
- With no HQ configured, `bh hive ready` and `bh hive onboard` no longer ask for one, and
  `bh doctor` leaves out its HQ route and trust profile sections.

## `bh hq clone` and `bh host provision` no longer guess the HQ address

Without `hq.remote`, both used to take `<your gh login>/beadhive-hq` when there was no terminal or
`--auto` was passed, and `host provision` saved it. Now they stop before changing or contacting
anything, and never call `gh` to make up a name.

- **A script or image that relied on the derived name** must state the address. Ask the HQ's
  operator for it, then run `bh config set hq.remote <owner>/<repo>` before `bh hq clone` or
  `bh host provision`, or put `hq.remote: <owner>/<repo>` in the `--answers` file. The answers
  file's value is now used and saved; until now it was read and ignored. If it differs from the
  configured `hq.remote`, provision exits 2. It also exits 2 if the
  value names another repository than the origin of an HQ already on the host (compared only when
  no `hq.remote` is saved), or is not an
  address `bh` can use, which includes one carrying credentials.
- **On a terminal** you are asked for the address. No name is suggested.
- **No change** for a host with `hq.remote` set, with an HQ already cloned that has an origin, or
  attached to a central HQ (SQL or API).
- **An HQ here without an origin** states no address: `bh host provision` refuses until
  `hq.remote` is set.
- `--dry-run` refuses the same way when the real run would.
- `bh hq init --create` is unchanged.

## Upgrade one store from bd 1.3.x to 1.4.x

For one person with one machine and one bead store. If more than one machine uses the store, stop
and follow [the full runbook](#bd-134--140--the-store-migration) instead: two copies upgraded
separately cannot be merged again. If one shared server holds several of your stores, read
[that section](#several-stores-on-one-shared-server) before you start.

**The upgrade is one way.** bd 1.3.x cannot open an upgraded store. The only way back is to
restore the copy from step 3, and everything written after that copy is lost. `bh` never upgrades
a store by itself.

Run every step in one shell, in the main checkout of the repository (not in a git worktree, which
holds only part of `.beads`). This command takes you there from any checkout or worktree:

```sh
cd "$(dirname "$(git rev-parse --path-format=absolute --git-common-dir)")"
```

An embedded store (made by a plain `bd init`) has no server: skip every `bd dolt start`,
`bd dolt stop` and `bd sql` below, except in the first command of step 3, which works as it is.

### 1. Check

```sh
bd version
bd dolt start                      # "already running" is fine
bd count
```

If bd is 1.4.x and the store is not upgraded, `bd count` refuses with
`database is at v66, binary expects v74`. `bh setup check`, `bh hive ready` and a failed
`bh work claim` say that the store needs an upgrade. bd may also print
`Smart gate (BD_SMART_GATE): auto-applying ... migrations` above its refusal: the store is still
not upgraded. If bd is 1.3.x, `bd count` prints a number.

### 2. Push, with bd 1.3.x

Stop everything that writes to the store first, such as agents and `bh work` sessions.

bd 1.4.x cannot push a store that is not upgraded. If it is already installed, download bd 1.3.4
from the [beads release page](https://github.com/gastownhall/beads/releases/tag/v1.3.4), unpack it
into its own folder and point `OLD_BD` at that file. Otherwise your `bd` is the old one.

```sh
OLD_BD=bd                          # or: OLD_BD=/path/to/unpacked/bd
"$OLD_BD" dolt commit -m 'before the bd 1.4 upgrade'    # "Nothing to commit." is fine
"$OLD_BD" count                    # write the number down
"$OLD_BD" list --limit 1           # and one bead you know
"$OLD_BD" dolt remote list
"$OLD_BD" dolt push                # skip if no remote is listed
```

If the push is rejected, stop here and sort that out first. With no remote at all, the copy from
step 3 is your only backup.

### 3. Back up

The copy must be made with the server stopped. Ask bd where the data is, then stop the server:

**A Dolt server that you run yourself** (a service or a container): skip `bd dolt start` and
`bd dolt stop` in every step. Here, stop your server, set `DATA` to its data folder by hand in
place of the first two commands below, and start it again after the copy.

```sh
DATA=$({ bd dolt start || bd dolt status; } 2>&1 | sed -n 's/^ *Data: *//p')
bd dolt stop
bd dolt status
ps ax -o pid,command | grep '[d]olt sql-server'    # no server for this store may be listed
```

`bd dolt status` must say `not running`, `not reachable` or `embedded`. If it says `running`, or
`ps` lists a server for this store (one in a container does not show there), do not go on.

```sh
DB=$(sed -n 's/.*"dolt_database": *"\([^"]*\)".*/\1/p' .beads/metadata.json)
BK=~/bd-backup-$(date +%Y%m%d-%H%M%S)
mkdir "$BK" && cp -a .beads "$BK/beads" && cp -a "${DATA:?}" "$BK/data" &&
  test -d "$BK/data/${DB:?}/.dolt" && echo "backup is complete" || echo "DO NOT GO ON"
```

Go on only after `backup is complete`. Keep that folder until you are sure of the upgrade, and
note `BK` and `DATA`.

### 4. Upgrade

Install bd 1.4.x if you have not (`brew upgrade beads`, or the way you installed it), then:

```sh
bd version                         # 1.4.x
bd dolt start                      # step 3 stopped the server
bd migrate schema
```

`✓ Schema already at v74` is success, also on the run that did the upgrade. bd may refuse first:

- `pending schema migrations alter pre-existing dirty tables`: run
  `bd dolt commit -m 'before the bd 1.4 upgrade'`, then `bd migrate schema` again.
- `refusing to auto-apply ... schema migrations to a remote-backed database`: usual for a store
  with a remote. bd cannot tell whether another machine shares it. **Only if this machine is the
  only one**, run:

  ```sh
  bd migrate schema --force
  ```

### 5. Verify

```sh
bd sql 'SELECT MAX(version) FROM schema_migrations'    # 74
bd count                                               # the number from step 2
bd list --limit 1                                      # the bead from step 2
bd dolt push                                           # skip if you have no remote
bh hive ready -v
```

### Way back

This restores the copy from step 3. Writes made since are lost. Use the same shell, or set `BK`
and `DATA` again, and go to the main checkout. Stop the server (or your own service):

```sh
bd dolt stop
bd dolt status                     # must not say "running"
ps ax -o pid,command | grep '[d]olt sql-server'    # no server for this store may be listed
```

A server in a container does not show in `ps`. Only when no server for this store is running:

```sh
mv .beads "${BK:?}/beads-upgraded" && cp -a "$BK/beads" .beads
mv "${DATA:?}" "${BK:?}/data-upgraded" && cp -a "$BK/data" "$DATA"
```

Then put bd 1.3.x first on `PATH` again (with Homebrew, use the unpacked release from step 2),
and:

```sh
bd dolt start                      # or start your own service
bd count                           # the number from step 2
```

If you pushed the upgraded store, the remote still holds it, and a `bd dolt pull` would upgrade you
again. To overwrite the remote with the restored store, run `bd dolt push --force` with bd 1.3.x,
before any pull.

### Several stores on one shared server

The stores share one data folder, so make **one** copy before the first upgrade and use only that
one to go back. Going back takes every store back.

1. Do steps 1 and 2 in the main checkout of every store.
2. In one of them, set `DATA` and stop the server as in step 3. Then make the one copy, with the
   main checkouts listed in `STORES`:

   ```sh
   STORES=(/path/to/first /path/to/second)
   BK=~/bd-backup-$(date +%Y%m%d-%H%M%S)
   COPIED=no
   mkdir "$BK" && cp -a "${DATA:?}" "$BK/data" && COPIED=yes
   n=0
   for s in "${STORES[@]}"; do
     n=$((n+1))
     DB=$(sed -n 's/.*"dolt_database": *"\([^"]*\)".*/\1/p' "$s/.beads/metadata.json")
     test $COPIED = yes && cp -a "$s/.beads" "$BK/beads-$n" && test -d "$BK/data/${DB:?}/.dolt" &&
       echo "backup is complete: $s" || echo "DO NOT GO ON: $s"
   done
   ```

   Go on only when every store has printed `backup is complete`.

3. Do steps 4 and 5 in each checkout.

To go back, stop the server once and check that it is down:

```sh
bd dolt stop
bd dolt status                     # must not say "running"
ps ax -o pid,command | grep '[d]olt sql-server'    # no server for this store may be listed
```

A server in a container does not show in `ps`. Only when no server for these stores is running:

```sh
n=0
for s in "${STORES[@]}"; do
  n=$((n+1))
  mv "$s/.beads" "${BK:?}/upgraded-$n" && cp -a "$BK/beads-$n" "$s/.beads"
done
mv "${DATA:?}" "${BK:?}/data-upgraded" && cp -a "$BK/data" "$DATA"
```

Put bd 1.3.x back, run `bd dolt start` once, then `bd count` in each checkout, and
`bd dolt push --force` in each one you had pushed after its upgrade.

## bd 1.4.0 → 1.4.2 — a binary swap

**Applies from v0.54.16**, the first release whose `latest` channel ships bd 1.4.2; v0.54.15 and
earlier ship bd 1.4.0.

bd 1.4.1 and 1.4.2 add no schema migration: a store stays at v74 (ignored schema v31), nothing
migrates on open, and 1.4.0 and 1.4.2 clients can use one server, in either order (bh-jwmdl7,
disposable stores, x86_64 Linux). Upgrade with `nix profile upgrade latest` (the entry name that
`nix profile list` shows) and check `bd version`. Hosts may stay on 1.4.0; bh accepts both.

**The shared server: wait with the restart.** 1.4.1 and later start a bd-managed Dolt server with
`secure_file_priv` set, and 1.4.2 prints a warning on stderr for each command while a server that bd
started runs without it, which is the case for one that 1.4.0 started. **Do not restart for this
until every client of the server is on bd 1.4.1 or later**: a 1.4.0 that starts it again leaves the
setting out. Then restart it once, from a hive that uses it. A restart interrupts every client of
the server.

- **`dolt.server_credentials` unset:** `bd dolt stop && bd dolt start`. If the server got its
  credentials from the shell that started it, restart it from such a shell.
- **`dolt.server_credentials` set:** a plain restart starts the shared server without the S3
  credentials bh injects, and later `s3://` pushes and pulls fail. bh injects them only when it
  starts the server itself (a clone, a first hydration, a storage migration), while any bd command
  auto-starts a stopped server without them. So pause other work on the host and restart from a
  subshell that holds them, using the installed environment's `python`
  ([credentials](TWO-STORES.md)):

  ```sh
  dir="$(mktemp -d)"
  python -m beadhive.dolt_server_credentials render --path "$dir/env" --format shell &&
    (. "$dir/env" && bd dolt stop && bd dolt start)
  rm -rf "$dir"
  python -m beadhive.dolt_server_credentials status
  ```

  `status` names any variable the running server is `missing`; restart again if it does.
- **A server run by systemd or launchd:** bd did not start it, so bd prints no warning for it and
  no restart is needed for this. The commands above do not apply to it.

Every other server bd started (a hive's own server-mode server) warns in the same way: restart each
from its own hive.

**Closing beads.** From 1.4.1 a bead that is only assigned by name (not `in_progress` or
`hooked`) can be closed by anyone; 1.4.0 refused a close by anyone but the assignee. A live claim
is still protected. Also new: `bd prune` keeps a closed bead that a live bead depends on, and
`bd close` records `CLAUDE_CODE_SESSION_ID` as `closed_by_session`.

## `bh bd github push` is refused

`bh bd github push` and `bh bd github sync` (and the same through `bh hq bd`) are refused for every
seat; `bh bd github pull` still runs. The way to publish is `bh contrib publish`. Only those two
commands are guarded: `bd` run directly, `bh toolchain exec` and `bh checkpoint run` are not.

## `bh contrib publish` shows the issue, then sends it

The first run shows the target repository, title, text and labels, opens an approval for exactly
that content, and stops. After a person approves, run the same command again to send it. An edit
needs a new approval. A gate you opened by hand (`bd gate create`) no longer counts as one.

- bh creates the issue itself. It needs `beadhive[github]` installed and a GitHub token
  (`GITHUB_TOKEN`, `GH_TOKEN` or `gh auth login`); no plugin has to be enabled.
- The target is the store's `github.owner` and `github.repo`, on github.com only.
- Only new issues: updating one isn't supported yet. `--external-ref` is now refused.
- Title and body are held to GitHub's limits (256 and 65,536 characters). Characters that show as
  nothing or as a blank appear as `<U+XXXX>` with a warning; the bytes sent are the approved ones.
- bh never sends again by itself. If the result of a send is unknown it says what to check by hand.
- Only a person may approve. bh refuses an approval that names an agent seat (`contrib/`, `dev/`
  and the rest) or whose author it cannot read. It **cannot prove** who resolved a gate: an agent
  that resolves one under a person's name is not detected.

**Approve on the host that publishes**: who resolved a gate is recorded in the gate's events,
which do not travel between hosts. An approval made elsewhere is refused; reopen the gate and
approve it on the publishing host.

**What is pushed, and when.** With a state remote, publish always pulls first (a remote that was
never pushed holds nothing, so that is not a failure). It pushes only if the hive already pushes
by itself (`hive.sync.auto_push` or `hive.sync.single_pusher`): then once before the call and once
after the result, and a push sends **all bead state of the hive**, not only this bead. Otherwise
publish pushes nothing, says so on the screen and the gate, and another host cannot see the send
until bead state is synced: publish from one host only. A normal hive sync also pushes the
repository's unpushed code commits; pushing bead data by hand is described under
[`work.state_push`](CONFIGURATION.md#work-state-push). A
**pull-only** hive (`kind: external`, `contribution: pull` or `no-push`) is never pushed, whatever
`auto_push` says, so no other host ever sees its sends: publish it from one host only.

One store on one host creates an issue once. Across hosts that holds only as far as the state
remote does: where the hive pushes by itself, bh pushes its "sending" record before the call and
refuses if the pull or that push fails. It does **not** hold where bh does not push, for hosts
that share one database with no remote (two runs at the same moment can both send), under the
`open` write policy (the push goes to a per-frame ref, which does not stop another host), or for
a send made by any other means.

## Removals that now refuse: `--discard`

Scripts that run `bh work abandon <id> --rm` can now be refused, with a non-zero exit and nothing
changed: while the worktree holds uncommitted work, or ignored files found nowhere else (env
files, keys, databases, nested repositories). `bh worktree rm` (also with `--force`),
`bh hive retire` and `bh hive reclaim` refuse for the ignored files in the same way. Read the
list in the refusal, save what you need, then add `--discard`. Do not add it to a script
unconditionally: it deletes what it lists. `bh hive retire --purge` and
`bh hive reclaim --purge` also check the main clone. Files bh and bd write again do not count;
run records under `.bh/` and a beads database in the clone do.
`--discard` deletes what is there when it runs, which can be more than the refusal listed.

`bh host retire` reclaims every hive the same way, so it now reports a hive that holds such files
as refused and keeps its clone. Save what you need, or delete it with
`bh hive reclaim <hive> --discard`, then run `bh host retire` again.
See [WORKTREES](WORKTREES.md#removing-on-purpose---discard).

## bd 1.3.4 → 1.4.0 — the store migration

**Status: the pin is released; the migration is per store.** `packages.<system>.latest` ships bd
1.4.2 from v0.54.16 (1.4.0 from v0.53.0 until then; see [1.4.0 to
1.4.2](#bd-140--142--a-binary-swap)) and `packages.<system>.stable` ships bd 1.3.4, both with Dolt
2.7.7 (the cutover pin, `bh-evydg6`; operator decision 2026-12-17, option A). `default` and `beads`
stay on the stable toolchain, so upgrading an existing profile never delivers bd 1.4.x; install the
latest toolchain deliberately (`#latest`). The Docker image and `docker/toolchain-metadata.json`
follow `latest`. Installing bd 1.4.0 does not migrate a store: run this section for each store you
have. `stable` is promoted by fast-forward from released tags of `main`, so the same `bh` ships in
both: bh therefore never compares `bd` versions to decide anything but the store. It refuses a
tagged 1.3.x bd by name when the hive's store is at schema v74 (the message names the bd, the store
schema, the minimum bd 1.4.0 and `RELEASED_BD_ADVICE`), before bd's own schema-skew error; on a v66
store a 1.3.x bd keeps working (`bd_floor.MIN_ATOMIC_CLAIM_BD` stays 1.3.4), and a bd 1.4.x on a v66
store is bd's own refusal (reads fail with `database is at v66, binary expects v74`; migrate and
pull refuse on a remote-backed store), after which `bh setup check`, `bh hive ready` and a failed
claim say how to upgrade ([one machine](#upgrade-one-store-from-bd-13x-to-14x)).
`scripts/check-channel-toolchain.py --channel` holds each channel's bundle to its range (`stable`:
1.3.4 up to, not including, 1.4.0; `latest`: 1.4.0 or newer). This section is the runbook. It was
rehearsed on copies of all 39 databases of the factory's shared server
([bh-wu4iq3](spikes/bh-wu4iq3-bd-1-4-0-migration-rehearsal.md)); the test lane is
[bh-2jtgy2](spikes/bh-2jtgy2-bd-1-4-0-test-lane.md). Back up first (Phase 1) before you run any step
on a live store.

**Read this first:**

- The store migration is **one-way** (schema v66 → v74, `bd migrate schema`). bd 1.3.4 refuses
  a migrated store (`schema version mismatch: database is at v74, binary knows up to v66`), so
  every `bd`, `bd serve` and Gas City that touches a store moves together.
- **One migrator per hive.** For each hive, exactly one clone migrates and pushes: the hive's
  writer (a cut-over hive's `bh_writer.frame`, a legacy hive's lease holder). Every other clone
  adopts. Two clones that both migrate fork the schema, and bd cannot merge them afterwards.
- **Adopt with the old bd.** bd 1.4.0 cannot adopt an existing unmigrated database: its
  `bd dolt pull` stops at the remote-migrate gate and `bd bootstrap` does nothing
  (`"action": "none"`). bd 1.3.4's `bd dolt pull` of the migrated remote fast-forwards the clone
  to v74. So an adopter pulls with the old bd **after** its migrator has pushed, then switches.
- **Commit working sets first.** 17 of the 39 rehearsed databases had uncommitted `issues` rows
  and bd 1.4.0 refused to migrate them until `bd dolt commit` ran with the old bd.
- **Gas City 1.5.2 first.** gc 1.5.1 cannot open a v74 store. Upgrade every gc to 1.5.2 before
  bd 1.4.0 reaches any `PATH` a city uses.
- **No push until verified.** Up to a database's first push of the migrated schema, rollback is
  local (restore the cold copy). After it, every clone of that hive is affected.

Hosts: **the factory** (x86_64 Linux; the shared Dolt server with 39 databases, one
`bd serve` per hive, the `gascity-trial` city), **xeno-mac** (macOS arm64; writer of
`bh-infra`), and **the frames** (clones only). Each step says where it runs. The HQ SQL server
that hq-service reads holds hq-service's own tables, not a bd store, and is not touched; check
that its database has no `schema_migrations` table. The factory's `hq` database on the shared
server is the HQ hive's bd store and is migrated like any other.

### Phase 0 — the day before (no downtime)

1. **The pin change** (every host installs it later): the
   [pin checklist](spikes/bh-wu4iq3-bd-1-4-0-migration-rehearsal.md#pin-checklist-for-cutover-day-not-applied),
   items 1-12 and 16-18, as one change, green with `just test-bd-next all all 4 test` and
   `just test-bd-next fence-canary`, landed and released. **Preflight: four pre-GO beads must be
   landed before cutover** (the decision `bh-sdm68x` depends on all four): `bh-h4a82k.6` (fence
   the four new v74 tables), `bh-h4a82k.7` (`bh hive migrate-storage` refuses by name on bd
   1.4.x), `bh-h4a82k.8` (a read that wakes an expired defer on a non-writer 1.4.0 replica) and
   `bh-h4a82k.9` (real_service helpers pass `own_store_env()`). Items 9 (the fence classification of
   the four new versioned tables) and 17 (`bh hive migrate-storage` on 1.4.0) need their own
   decisions first. Items 13-15 are the host steps below. Installing that release on a host
   **is** the bd upgrade; do not install it anywhere before Phase 2.
2. **Gas City 1.5.2** on every host with a city (factory: `/data/bees/beadhive/gascity-trial`,
   whose `path/bd` links `~/.local/bin/bd`; `~/scratch/gc-sandbox`): stop the city (`gc stop`
   in the city; it also stops the city's Dolt server) and the machine-wide supervisor
   (`gc supervisor stop`), install gc 1.5.2, and start neither until Phase 2 is done. Check:
   `gc version` prints `1.5.2`. Builds of gc `main` from 2026-10-07 to 2026-11-18 run
   `bd migrate schema` at every `gc start`; none may run where bd 1.4.0 is on `PATH`.
3. **Dolt at least 2.6** on every host: `dolt version` (the factory and its pin: 2.7.7). For each
   running `dolt sql-server`, `readlink -f /proc/<pid>/exe` (macOS: `ps -o comm= -p <pid>`)
   must be a 2.6+ binary.
4. **The environment check, on every host.** None of these may be set anywhere a `bd` runs:
   `BEADS_DOLT_SERVER_PORT` and `BEADS_DOLT_PORT` (bd 1.4.0 reads either as "an external
   server, never start one"), `BD_ALLOW_MIGRATE`, `BD_ALLOW_REMOTE_MIGRATE` (either lets the
   first 1.4.0 command migrate without asking) and `BD_IGNORE_SCHEMA_SKEW` (lets bd 1.3.4 open a
   migrated store). Print names, never values:

   ```sh
   VARS='BEADS_DOLT_SERVER_PORT|BEADS_DOLT_PORT|BD_ALLOW_MIGRATE|BD_ALLOW_REMOTE_MIGRATE|BD_IGNORE_SCHEMA_SKEW'
   env | cut -d= -f1 | grep -E "^($VARS)$"
   grep -l -E "$VARS" ~/.bashrc ~/.profile ~/.bash_profile ~/.zshrc ~/.zshenv \
       ~/.config/environment.d/* /etc/environment /etc/profile.d/* 2>/dev/null
   # Linux: units and drop-ins, and every running bd
   grep -rl -E "$VARS" /etc/systemd/system ~/.config/systemd 2>/dev/null
   for p in $(pgrep -x bd); do tr '\0' '\n' < /proc/$p/environ | cut -d= -f1 \
       | grep -E "^($VARS)$" | sed "s/^/pid $p: /"; done
   # macOS: launchd
   for v in BEADS_DOLT_SERVER_PORT BEADS_DOLT_PORT BD_ALLOW_MIGRATE BD_ALLOW_REMOTE_MIGRATE \
       BD_IGNORE_SCHEMA_SKEW; do [ -n "$(launchctl getenv $v)" ] && echo "launchd: $v"; done
   grep -l -E "$VARS" ~/Library/LaunchAgents/*.plist 2>/dev/null
   ```

   Every command must print nothing. The factory printed nothing on 2026-12-14.
5. **Inventory, on every host.** Record, for the rollback and the order:
   - the hives: `bh host beads status --all`;
   - every store server: `ps -eww -o pid=,args= | grep -E '[d]olt sql-server'`, and for each
     `readlink /proc/<pid>/cwd` or its `--config` file's `data_dir` (the factory: the shared
     server `beadhive-dolt-hive`, data dir `/data/bees/beads/shared-server/dolt`, also reachable
     as `~/.beads/shared-server/dolt`; homelab's own server; the city's server);
   - every bd proxy: `ps -eww -o pid=,args= | grep -E '[b]d db-proxy-child'` (the factory ran a
     bd **1.3.0** proxy on 2026-12-14: it must be stopped with the rest);
   - the databases: `ls /data/bees/beads/shared-server/dolt` (directories other than `.dolt*`);
   - **the before-counts, taken now with the old bd** (`bd -C <checkout> count --json` per
     hive): bd 1.4.0's `bd sql` refuses an unmigrated database, so the count the later phases
     compare against cannot be taken after the upgrade. Write each down; this is the "Phase 0
     count";
   - the old bd's store path, kept for Phase 3 after the upgrade has moved `bd`:
     `readlink -f "$(command -v bd)" | tee ~/bd-1.3.4-path` (factory:
     `/nix/store/ks17wgh76kx9h7yl1pqqh42f8jk8ic1l-beads-1.3.4/bin/bd`).
6. **The migrator of each hive.** In each hive checkout:
   `bd -C <checkout> sql --json 'SELECT frame FROM bh_writer WHERE id = 1'` and
   `bd -C <checkout> sql --json 'SELECT frame FROM bh_local_ident WHERE id = 1'`. Equal: this host migrates
   that hive. A hive without `bh_writer` is legacy: its migrator is the host holding its lease
   (`bh host lease` on each host). Databases with no hive checkout on any host (on the factory:
   `beads_global`, `_HUB_ISSUES_NO_IDS`, `rst`, `bex`, `unp`, `exh`, `fork_beads`, `jsmd`, `jsmm`
   as of 2026-11-29) are migrated by the host that serves them. Write the table down.
7. **Disk.** The cold backup needs the databases' size (7.4 GB on the factory, without
   `.dolt/tmp` and `.dolt_dropped_databases`) on a disk that keeps 10 GB free afterwards:
   `df -h /data /home/bees`. On 2026-12-14 `/data` had 18 GB free and `/` 27 GB: back up to `/`.
   Reclaiming `.dolt/tmp` (14.9 GB) or the dropped databases (17.6 GB) is a separate operator
   decision.
8. **Optional restore-attested snapshots with the old bd** (outside `.beads`), for hives whose
   writer is this host: `bh backup snapshot --hive <hive>` (and `bh backup snapshot --hq`). Each
   leaves a restored scratch copy in `.dolt_dropped_databases` on the server's disk (2.5 GB for
   `bh`): check `/data` first. The cold copy in Phase 1 is the rollback this runbook relies on.

### Phase 1 — the window opens: quiesce and back up (old bd)

Steps 1 to 3 on every host (any order), then step 4 on every host, then step 5. Step 4 must not
start anywhere before every migrator finished step 3.

1. **Stop everything that writes.** Loops and seats (`systemctl list-units 'bh-loop-*'`, then
   `sudo -n systemctl stop` each), agents, `bh work` sessions, and the city (Phase 0 step 2). Then every
   `bd serve`: `bh host beads disable --hive <hive>` where the host daemon supervises it,
   otherwise `bh host beads stop --hive <hive>`. Check: `bh host beads status --all` shows no
   `running`. Stop each bd proxy from Phase 0 step 5 by its pid (`kill -TERM <pid>`; `kill -0 <pid>`
   must then fail).
2. **Commit each working set with the old bd**, migrators only, after looking at it. In each hive
   checkout this host migrates:

   ```sh
   bd -C <checkout> sql --json 'SELECT table_name, staged, status FROM dolt_status'
   bd -C <checkout> dolt commit -m 'pre bd 1.4.0 migration: commit the working set'
   ```

   Uncommitted `issues`, `labels` or `dependencies` rows are someone's write that was never
   committed; committing publishes it at the next push. An adopter clone (not the migrator) with
   a dirty working set of bd tables: stop and find out why before going on.
3. **Publish with the old bd**, migrators only: `bh bd dolt push` in each hive checkout (bh lets
   it through for the writer only; [BEADS-SYNC.md](BEADS-SYNC.md)). The `bh` store's push runs a
   whole-store `dolt fsck` of 7 to 10 minutes: run it with `BEADS_FSCK_TIMEOUT=15m`.
4. **Pull with the old bd**, adopters only (every clone that is not its hive's migrator):
   `bh bd dolt pull` in each hive checkout. The clone must then have no commit of its own ahead
   of the remote.
5. **Cold backup**, every host that serves a store. Stop the server, copy, restart nothing yet.
   On the factory:

   ```sh
   sudo -n systemctl stop beadhive-dolt-hive-watchdog.timer beadhive-dolt-hive
   systemctl show -p MainPID --value beadhive-dolt-hive        # must print 0
   STAMP=$(date -u +%Y%m%dT%H%M%SZ)
   BK=/home/bees/backups/bd-1.4.0-premigrate-$STAMP
   SRV=/data/bees/beads/shared-server/dolt
   mkdir -p "$BK"
   cd "$SRV" && for d in */ .doltcfg; do cp -a "$d" "$BK/"; done
   mkdir -p "$BK/.dolt" && find .dolt -maxdepth 1 -mindepth 1 ! -name tmp -exec cp -a {} "$BK/.dolt/" \;
   ls "$SRV" > "$BK/source.list"; du -sb "$BK"
   ```

   Leave the copy unchanged. On a host whose stores live under each hive's `.beads` (a
   per-hive server), stop that server (`kill -TERM <pid>`) and copy its data directory the same
   way. The rehearsal measured 3.2-3.5 s/GB on one disk.

### Phase 2 — migrators: upgrade, migrate, verify (no push yet)

On each migrator host (the factory, then xeno-mac for `bh-infra`; the order between them does
not matter, they migrate different hives):

1. **Upgrade every bd on the host together**: install the release from Phase 0 step 1 (on a Nix
   host `nix profile upgrade <name>`, or remove and add `github:beadhive/beadhive/<tag>#default`,
   as in [Move a host to 2.7.7](#move-a-host-to-277)). Check: `bd version` prints `1.4.2`
   (`1.4.0` from a release before the 1.4.2 pin; the rehearsal of this runbook used 1.4.0),
   `dolt version` 2.6 or later, `gc version` `1.5.2` where a city exists, and no other `bd`
   earlier on `PATH` (`type -a bd`).
2. **Start the store server.** Factory:
   `sudo -n systemctl start beadhive-dolt-hive beadhive-dolt-hive-watchdog.timer`; check
   `systemctl is-active beadhive-dolt-hive` and `ss -ltn 'sport = :3308'` (one `LISTEN`). Keep
   every hive this host does not migrate (on the factory, `bh-infra`) stopped until its Phase 3:
   bd 1.4.0 refuses to open it until then.
3. **Migrate each database this host migrates, one at a time**, from its hive checkout:

   ```sh
   bd -C <checkout> migrate schema --json   # expect the remote-migrate gate on a remote-backed hive
   bd -C <checkout> migrate schema --force --json   # only the designated migrator, only once
   ```

   The first command refuses on a remote-backed database (that is the gate:
   `refusing to auto-apply 8 pending schema migrations to a remote-backed database`); `--force`
   is the migrator's confirmation (bd's own documented option; the rehearsal removed the copy's
   remote instead and did not run `--force`). A database with no checkout gets a migration
   workspace:
   a directory with `.beads/metadata.json` = `{"backend": "dolt", "database": "dolt",
   "dolt_mode": "server", "dolt_database": "<db>", "dolt_server_host": "127.0.0.1"}`,
   `.beads/dolt-server.port` = the server's port, and `.beads/config.yaml` =
   `dolt: {auto-start: false}` (the rehearsal's `workspace()`), then `bd -C <dir> migrate schema
   …` as above. Expect about 16-24 s per database with 39 on the factory's server, about 12
   minutes for all of them. A refusal naming `dirty tables` means Phase 1 step 2 was skipped
   for it.

   `bd migrate --force --json` can report `applied 0` even when it applied the migrations. Do
   not trust that field: check the database's `dolt_log` for the migration commit, or
   `SELECT MAX(version) FROM schema_migrations` (74), before running it again.
4. **Verify each database** (from its checkout, bd 1.4.0):

   ```sh
   bd -C <checkout> migrate schema --json          # "status": "current", a no-op
   bd -C <checkout> sql --json 'SELECT MAX(version) FROM schema_migrations'   # 74
   bd -C <checkout> recompute-blocked --json
   bd -C <checkout> count --json                   # equals the Phase 0 count
   bd -C <checkout> doctor --json                  # read the checks: no "error" status
   ```

   bd doctor exits 1 on warnings alone, so read its checks rather than its exit code.
   `bd sql` and `count` work only once the database is migrated, which is why the comparison
   count comes from Phase 0 step 5. An `error` on `Repo Fingerprint` alone is not a migration
   failure. It means the stored `repo_id` no longer hashes the checkout's `origin`, usually
   because of a re-init from another checkout, a renamed repo or an init before the remote
   existed. Compare the stored value with the one before the migration; if they are equal,
   continue. The fix is `bd migrate --update-repo-id` on the writer; run it with `--dry-run`
   first. The dry run and the follow-up `bd doctor --json` both open the store (a 1.4.0 open
   can wake expired defers), so they fall under the operator go
   ([bh-bqf3bh](spikes/bh-bqf3bh-repo-fingerprint-diagnosis.md)). On a cut-over hive also check
   the fence: the 44 triggers survive the migration unchanged.

   ```sh
   bd -C <checkout> sql --json \
       "SELECT COUNT(*) FROM information_schema.triggers WHERE trigger_schema = DATABASE()"
   ```

   The four versioned tables v74 adds (`epoch_minted_addresses`, `id_tombstones`,
   `issue_versions`, `store_epoch`) are guarded like the others (`bh-h4a82k.6`), but the
   migration creates them without triggers. Until the fence install is re-run on the writer, the
   node reports `guard: 44 of 56` and refuses to act as writer (adopt stops with "guard
   incomplete"), and the four tables are unfenced. On the hive's **writer** (the frame its
   `bh_writer` names), with the hive quiet, re-run the install:

   ```sh
   bh hive fence repair <hive>     # 44 -> 56 of 56 triggers; a re-run prints "nothing to repair"
   bh hive fence status <hive>     # triggers 56 of 56 on this node
   ```

   `repair` re-runs the idempotent install (`FenceNode.install`, `bh-h4a82k.10`): it adds the
   12 missing triggers in one local commit and never resets, seeds or pushes; that commit rides
   step 5's push, and every replica gets the triggers when it pulls. It refuses, changing
   nothing, on a replica and on a hive that is not cut over. Do **not** use
   `bh hive fence cutover` for this: its re-run resets the node to the remote head, which before
   step 5 is the unmigrated schema.

   **If any check fails, stop and roll back (below); nothing has been pushed.**
5. **Publish the migrated schema**, now: `bh bd dolt push` in each migrated checkout (again
   `BEADS_FSCK_TIMEOUT=15m` for `bh`). After this the database's rollback involves its remote.
6. **Git hooks**, in each hive checkout (once per clone; the hooks live in the clone's git
   directory): `bd -C <checkout> migrate hooks --dry-run` shows what bd 1.4.0 would change in
   hooks an older bd installed, then `bd -C <checkout> hooks install` (marker-managed sections;
   content outside bd's markers, such as lefthook's, is kept). Not rehearsed: the rehearsal's
   workspaces were not git checkouts. Read the dry run before installing in a lefthook repo.
7. **Start the services**: `bh host beads enable --hive <hive>` (or `start`), the city
   (`gc supervisor start`, then `gc start`; gc 1.5.2 refuses an unmigrated store and prints the
   `bd migrate schema` command it wants: do not run that on an adopter), the loops and seats.
8. **Verify each hive**: `bh hive ready -v` in its checkout; one read and one write:

   ```sh
   bh bd count --json
   bh bd create 'bd 1.4.0 migration probe' -t task --json   # note the id
   bh bd close <id> --reason 'bd 1.4.0 migration probe'
   ```

   and `bh host beads status --all` shows every `bd serve` `running`. `bh doctor` takes about
   30 minutes on the factory: start it in the background.

### Phase 3 — adopters: pull with the old bd, then upgrade

On every host for every hive it does not migrate (xeno-mac for the factory's hives, the factory
for `bh-infra`, every frame), **after that hive's migrator finished Phase 2 step 5**:

1. **Pull the migrated schema with the old bd** (from Phase 0 step 5), in each hive checkout:

   ```sh
   OLD_BD=$(cat ~/bd-1.3.4-path)
   "$OLD_BD" -C <checkout> dolt pull
   "$OLD_BD" -C <checkout> count --json   # now refused: "database is at v74" (expected)
   ```

   On a host that has not upgraded yet this is the ordinary `bh bd dolt pull`. On a host that
   has (the factory, for `bh-infra`), use the stored path: the Nix store keeps the 1.3.4 binary
   until the profile generation that holds it is garbage-collected. Never run `bd migrate` on an
   adopter, and never `bd bootstrap` (it does nothing on an existing database).
2. **Upgrade bd** on the host (Phase 2 step 1), if not done.
3. **Verify** as in Phase 2 step 4, minus the migration, then the hooks and the services
   (Phase 2 steps 6 to 8).

**A host-scoped phase must account for every registered hive.** Conformance (`bh hive ready`,
`bh doctor`) reads every hive registered on the host, not only the ones the phase touches: a
host that has upgraded bd while a registered hive it does not migrate is still at v66 (or has
not pulled v74) reads as non-conforming until that hive's Phase 3 is done. Before a host's phase,
list its registered hives (`bh host beads status --all`) and give each one an owner and a step;
run `bh hive ready` for all of them afterwards, not just the migrated ones.

**An adopter whose origin differs from HQ's declared remote must repoint first.** Check each
adopter clone's remote against the remote HQ declares for that hive (`bd -C <checkout> dolt
remote -v` against the hive's declared remote). If they differ, repoint the clone to the
declared remote before the step 1 pull; otherwise the pull fetches a stale lineage that never
receives the migrated v74 head.

**A Garage/S3-backed hive (`bh`) needs its own adopter step.** Its remote is an S3 endpoint, and
the first fetch of the migrated store can take 5 minutes or more, while bd's client gives up
after about 11 seconds. Do not rely on `bh bd dolt pull` there: run the fetch with the host's
`dolt` (2.6 or later, as Phase 2 step 1 checks), not bd's own dolt CLI, directly in the
database's directory so the fetch is not subject to bd's timeout. On a shared-server hive such
as `bh`, that directory is `<shared-server-dir>/<db>` (the factory:
`dolt -C /data/bees/beads/shared-server/dolt/bh fetch origin`); only a per-hive owned server
keeps it at `.beads/dolt/<db>`. Run it with the store's S3 credentials in the environment
(names only in any log), then `bh bd dolt pull` (a fast-forward from the local objects) and the
step 3 checks. Expect the fsck-length wait; do not start a second fetch.

**Emergency admission.** On 2026-12-18 the factory's emergency admission could not be used
during the cutover; `bh-54imu6` fixes it, and bh 0.53.1 is the first release containing the
fix. Before relying on it in a later cutover, confirm `bh --version` is 0.53.1 or later.

Frames that are being retired can be retired instead.

### Rollback

**Before a database's first migrated push** (Phase 2 step 5): local only.

1. Stop its writers and `bd serve` (Phase 1 step 1), and the store server (Phase 1 step 5).
2. Move the migrated database aside (do not delete it) and copy the cold copy back:
   `mv "$SRV/<db>" "$SRV/<db>.migrated-$STAMP" && cp -a "$BK/<db>" "$SRV/<db>"`.
3. Go back to bd 1.3.4: `nix profile rollback` (the whole toolchain goes back), or replace the
   toolchain entry with the previous release: `nix profile list` for its name,
   `nix profile remove <name>`, then `nix profile add github:beadhive/beadhive/<tag>#default`.
   Check `bd version` prints `1.3.4`. gc 1.5.2 works with bd 1.3.x and can stay.
4. Start the server and the services; check `bd count --json` equals the Phase 0 count and
   `SELECT MAX(version) FROM schema_migrations` is 66.

The rehearsal replayed steps 1, 2 and 4 on `hq` and `hl` (about 5 s each).

**After the push**: the remote holds v74. Restoring one clone is not enough: its next pull
fast-forwards to v74 again. Rolling back then means restoring every clone of that hive and
force-pushing the restored head over the remote, which discards every write made after the
migration. That is an operator decision; prefer fixing forward.

**Never** set `BD_IGNORE_SCHEMA_SKEW` to make bd 1.3.4 open a migrated store, and never let a
1.3.x bd write one.

### Timing (factory, estimated from the rehearsal)

About 50-65 minutes of downtime: 12 minutes of migration, 2 minutes of cold copy, and 20 to 30
minutes of pushes (two pushes of `bh`, each with its whole-store fsck). The breakdown is in the
[rehearsal report](spikes/bh-wu4iq3-bd-1-4-0-migration-rehearsal.md#the-full-window-estimated).

### What changes for users after the migration

- `bd ready` (and so `bh work ready`) no longer lists a bead with an unsatisfied `external:`
  dependency; claim and close refuse it too.
- A read can write: bd 1.4.0 reopens a deferred bead whose `defer_until` has passed (a
  `bd: wake N expired defer(s)` commit).
- bd's refusal wording changed for metadata, heartbeat and external dependencies
  ([bh-2jtgy2](spikes/bh-2jtgy2-bd-1-4-0-test-lane.md)); match exit codes or JSON, not text.

## 0.50.0 → next — the `bd` floor rises to 1.3.4; `stable` promotion is operator-gated

### Action required

- **`bd` 1.3.4 or newer is now the hard floor for claiming (release-channels ADR, OD5).** bd
  1.3.0 to 1.3.3 were accepted before; now `bh work claim` and the loop's claim route refuse
  them by name (`bd <found> is too old to claim beads safely: bh supports bd 1.3.4 or newer`).
  This reaches every install route, including PyPI, the installer and Homebrew, whose `bd` is
  yours to install. Upgrade `bd` to a released 1.3.x, 1.3.4 or newer, on every host that claims
  beads. The flake already pins 1.3.4. A dev, `HEAD` or rc build, or no `bd` on `PATH`, still
  passes the floor, as before. Verified against `MIN_ATOMIC_CLAIM_BD` in
  `src/beadhive/bd_floor.py` and `RELEASED_BD_ADVICE` in `src/beadhive/bd_version.py`.
- **The Beads API clients take the same floor (bh-6wfosk.3).** The Python client
  (`beadhive_beads_client`) and the Rust client (`crates/beadhive`, `bd_api_v0`) now refuse a
  `bd serve` that reports a bd below 1.3.4 at the handshake (`need API v0 and bd >=1.3.4,<2`),
  where they accepted 1.3.0 before. The refusal is handled like any incompatible service: under
  `work.beads.route: api` (the default) the command fails closed, and under
  `api+cli-fallback` it selects the `bd` route before running. The fix is the same upgrade.
  Verified against `MIN_BD_VERSION` in
  `packages/beadhive-beads-client/src/beadhive_beads_client/session.py` and
  `crates/beadhive/src/bd_api_v0/session.rs`.

### New: the flake's channel bundles

- `packages.<system>.stable` and `packages.<system>.latest` (bh-6wfosk.3, release-channels ADR
  Decisions 2 and 3) each install the Rust `bh` in the wheel channel (`packages.bh-native`)
  together with that channel's toolchain. Until the bd 1.4.0 pin (bh-evydg6) lands, both carry
  bd 1.3.4. `#default` is unchanged: the toolchain only, on bd 1.3.x (OD6).
- A bundle's `bh` is stamped with its channel: `bh --version --json` prints `release_channel`
  (`stable`, `latest`, or `null` for every other install route), and `bh doctor` shows it in the
  Install section. Nothing configures it. A bundle uses the toolchain's profile name
  (`beadhive-local-install-toolchain`), so `just local-install` treats it as the installed
  toolchain.
- In an environment in the Nix store, the native `bh`'s version-mismatch refusal (exit 70) now
  says to install the flake output again, not `uv tool install --reinstall`, which cannot write
  to the store.

### What changed for release operators

- `scripts/check-channel-toolchain.py` takes a required `--channel {stable,latest}`. `stable`
  refuses a tag whose bd is below 1.3.4 or at 1.4.0 and above; `latest` refuses below 1.3.4.
  `release.yml` passes `latest`, and still moves only `latest`.
- `--verify-bh` now builds what the channel installs: at a tag with the channel bundles, it
  builds `.#<channel>` and checks, with only the bundle on `PATH`, that its `bh` reports the
  project version, that its stamp is the channel, and that its `bd` is the version the check
  accepted. A tag from before the bundles (v0.50.0 and older) still builds `.#bh`.
- `promote-stable.yml` lost its `repository_dispatch` trigger, runs in the `stable-channel`
  environment and refuses unless that environment's operator-only gate is in effect, requires
  a 7-day soak from the GitHub release's `published_at` (or a written `soak_waiver`), and
  refuses rather than creates a missing `stable`. The steps and the environment spec are in
  [RELEASE-BUMP.md](RELEASE-BUMP.md#promoting-stable-bh-j7geev). Until `beadhive/infra`
  applies the environment, every promotion is refused. The environment gates the workflow
  only: `stable` has no ruleset, so a token with `contents: write` can still push it directly;
  a `stable` ruleset is an open operator decision
  ([RELEASE-BUMP.md](RELEASE-BUMP.md#what-the-environment-does-not-cover)).

## 0.44.1 → 0.44.2 — a frame rebind keeps the frame's principal (needs hq-service v0.1.9)

**Read this first:**

- With hq-service v0.1.9 (`bh-hq-2n6v`), a frame's SQL principal is minted once at admission and
  kept in `hq_principal_registry`. `bh hq authority rebind --frame` no longer renames it, and
  **no Gateway binding (`hq-authn.json`) edit follows a rebind**.
- bh 0.44.2 (`bh-fkuzyn`) frames take their principal from `GET /eligibility` instead of
  re-deriving it from the current grant, and bh 0.44.2 operator hosts accept a v0.1.9 rebind plan
  (`summary.principals_kept`) instead of refusing it.
- No new config key and no wire-schema change.

**Deploy order.**

1. hq-service v0.1.9 (all replicas that serve operator applies together).
2. bh 0.44.2 on **every frame and operator host**.
3. Then principal-changing frame rebinds.

A 0.44.1 frame re-derives its principal, so after such a rebind it is refused
`unprovisioned_principal`. A 0.44.1 operator host refuses the rebind against v0.1.9 and asks you to
upgrade hq-service to v0.1.8; that advice is wrong for v0.1.9. Upgrade bh instead, and do not work
around the refusal while any frame runs 0.44.1.

**Against older services.** Against hq-service v0.1.8, bh 0.44.2 behaves as 0.44.1: the rebind
carries the route to the new name, and you re-point the Gateway binding to `principal_after`.
Against v0.1.7 or older it still refuses, and now says to upgrade to v0.1.9.

**Direct-SQL route.** Nothing changes for the frame, which never re-derived its principal. The
SQL route's refusal of a principal-changing frame rebind now carries bh's own code,
`rebind_changes_derived_principal`, instead of hq-service's retired `rebind_would_orphan_route`;
scripts that match the old code should match the new one. A frame rebound with
`BH_HQ_REBIND_SQL_ONLY_FLEET=1` can now move to `hq.route: api` against hq-service v0.1.9 or
later.

See [HQ.md](HQ.md#authority-rebind) for the rebind section in full.

## 0.42.4 → 0.42.5 — rebind reminder and an ambiguity field (additive)

**Read this first:**

- On an SQL-only fleet, a `bh hq authority rebind --frame` applied under
  `BH_HQ_REBIND_SQL_ONLY_FLEET=1` that moves the grant-derived principal now prints a stderr
  reminder. stdout JSON is unchanged.
- `bh hq authority release-upgrade check` can add an `ambiguous_registered_principals` field. It
  is additive and only present in a rare case (below).
- No wire-schema change (it stays 2.38.0). No step is needed. The CLI-flag form of the opt-in is
  planned for a minor release (`bh-i6atyk`).

**Who should act.** Nobody has to. Operators who use the 0.42.4 opt-in will see the reminder, and
scripts that parse `release-upgrade check` output should tolerate one extra key.

### The rebind reminder

When the rebind moves a derived principal, stderr names each slot and its
`principal_before -> principal_after`. It also says the frame keeps its provisioned principal
(account, registry row and tables did not move) and cannot move to `hq.route: api` until
`bh-fkuzyn`. A re-run that moves no derived principal prints nothing.

### `ambiguous_registered_principals`

When more than one `hq_principal_registry` row matches the incarnation, `release-upgrade check`
keeps the derived principal and lists the candidates under `ambiguous_registered_principals`. The
key is absent otherwise. It is only reachable on a hand-edited registry that is missing its UNIQUE
`incarnation` key.

## 0.42.3 → 0.42.4 — a frame rebind on an SQL-only fleet keeps its principal (opt-in)

**Read this first:**

- On the direct-SQL route (`hq.route: sql`), `bh hq authority rebind --frame` still refuses a
  principal-changing rebind by default (`rebind_would_orphan_route`, nothing published). 0.42.4
  adds an opt-in for fleets where no frame is served through hq-service.
- The opt-in is `BH_HQ_REBIND_SQL_ONLY_FLEET=1` (`1`, `true`, `yes` or `on`). Set it for the one
  invocation only. Do not export it.
- A frame rebound this way cannot move to `hq.route: api` until `bh-fkuzyn`.
- No wire-schema change (it stays 2.38.0). Nothing else changes, and no step is needed unless you
  rebind frame grants on the SQL route.

**Who should act.** An operator who runs `bh hq authority rebind --frame` from an
`hq.route: sql` host.

### Pick the right path

`hq.route` is per host, and nothing in HQ state says reliably which frames hq-service serves. The
SQL operator writes the same `hq_principal_registry` that hq-service fronts, and hq-service keys a
frame by the name its grant derives. A principal-changing rebind from the SQL route could therefore
orphan a frame that is served through hq-service.

- **The fleet runs hq-service (a mixed-route fleet).** Rebind from an `hq.route: api` operator host
  against hq-service v0.1.8 or later, then re-point the frame's Gateway binding
  (`hq-authn.json`) to `principal_after`. See the 0.42.2 → 0.42.3 section below.
- **No frame of the HQ is served through hq-service (an SQL-only fleet).** Use the opt-in:

  ```sh
  BH_HQ_REBIND_SQL_ONLY_FLEET=1 bh hq authority rebind --frame <frame> ...
  ```

  The variable asserts that no frame is served through hq-service. Setting it for a mixed-route
  fleet defeats the guard.

### What the opt-in does

- Only the grant's `config_revision` moves. The frame keeps its provisioned principal, account,
  grants, `hq_principal_registry` row and `frame_<principal>_<epoch>_session` / `_evidence`
  tables. It needs no new credential and no Gateway re-point, and it keeps renewing and stays
  eligible.
- The provisioned name now differs from the name the grant derives. That is the limit: **a frame
  rebound this way cannot move to `hq.route: api`**, because hq-service would look it up by the
  derived name and an api rebind could not carry its route. This stays until `bh-fkuzyn` mints the
  principal once and carries it.
- It is an environment variable, not a flag, so the published wire catalog does not change in a
  patch release.
- Re-running is safe. A rebind that changes no derived principal (a re-run on a grant an earlier
  rebind already moved) publishes without the opt-in and leaves the frame's route alone.

### `release-upgrade check` names the registered principal

`bh hq authority release-upgrade check` now reports the registered principal (and its tables) for
the current incarnation. After a rebind it used to report the grant-derived name with
`provisioned: false`.

### Known issue: `bh-24uka7`

Right after any frame rebind, `accept_observation` and evidence posts can fail with `protected
accepted receipt identity invalid` until about three new-revision beats are accepted. It
self-heals, and no action is needed.

### Supersedes a 0.42.3 note

The 0.42.3 note that the direct-SQL route only refuses a principal-changing rebind is superseded
by this section. See [HQ.md](HQ.md#authority-rebind) for the rebind section in full.

## 0.42.2 → 0.42.3 — a frame rebind no longer orphans the frame (needs hq-service v0.1.8)

**Read this first:**

- `bh hq authority rebind --frame` used to leave the frame unable to renew. It changed the frame's
  SQL principal, and hq-service had no route for the new name. 0.42.3 together with hq-service
  v0.1.8 fixes that.
- Upgrade hq-service to v0.1.8 first, then bh to 0.42.3. Nothing else changes, and no step is
  needed unless you rebind frame grants.
- After a frame rebind that changes the principal, you must re-point the frame's Gateway binding
  (`hq-authn.json`) to `principal_after`. bh prints it, and hq-service does not do it for you.

**Who should act.** An operator of an HQ on `hq.route: api` who runs
`bh hq authority rebind --frame`, or who has already run it and has a frame that went stale.

### The bug

`bh hq authority rebind --frame <frame>` sets the frame grant's `config_revision` to the revision
the hive policy carries. The frame's SQL principal (`frame_<hash>`) is a hash over the grant's
authority fields, `config_revision` included, so the rebind **renamed the principal**. hq-service
had its registry route under the old name and no route for the new one. Renew and
`bh hq publish-registration` were then refused `unprovisioned_principal`, and the frame went
stale. [HQ.md](HQ.md) had promised the principal was kept; it now says it changes.

### Required server: hq-service v0.1.8

hq-service v0.1.8 (`bh-hq-c9s`; image
`ghcr.io/beadhive/hq-service@sha256:47704e0643ee11a68131403f650566501a137edd823bbb53ce3e5fec8e1159bf`)
carries the frame's registry route and its principal-keyed rows to the new principal in the
rebind's own commit, and lists them in the plan's `summary.routes_carried`.

Its operator publication account needs `GRANT UPDATE ON hq_principal_registry` (hq-service
`deploy/README.md`). Without that grant, a frame rebind over a routed frame is refused
`rebind_would_orphan_route` and nothing is written.

### What bh 0.42.3 does

- `bh hq authority rebind --plan --frame` and the apply show `principal_before` and
  `principal_after`, and `routes_carried`. The apply prints the Gateway re-point on stderr too.
- Against a pre-v0.1.8 hq-service (a plan with no `routes_carried`), bh refuses a frame rebind
  that renames, or may rename, a granted slot's principal. Nothing is signed or written.
  Against v0.1.8 the rename applies and prints the Gateway re-point.
- The `hive_policy_bound` repair hint from `bh host eligible --hive` now carries a
  `repair_caveat` that says the rebind renames the principal.
- The direct-SQL route refuses a principal-changing frame rebind (`rebind_would_orphan_route`,
  nothing published). The real fix there is `bh-hdx4c7`; 0.42.4 adds an opt-in for SQL-only
  fleets (see the 0.42.3 → 0.42.4 section above).

### After a rebind that changes the principal

Re-point the frame's Gateway binding in `hq-authn.json` to `principal_after`. A rebind whose grant
is already on the target revision renames nothing and needs no edit.

### Recover a frame an earlier rebind already orphaned

1. Upgrade hq-service to v0.1.8, with the `UPDATE` grant above.
2. Upgrade bh to 0.42.3.
3. Re-run the same `bh hq authority rebind --frame ...`. It finds the orphaned route by holder,
   instance, epoch and key, and carries it.
4. Re-point the Gateway binding to `principal_after`.
5. Renew the frame.

### Planned

`bh-fkuzyn` (server side `bh-hq-2n6v`) mints the principal once at admission and carries it, so a
rebind never renames it and never needs a Gateway edit. It is not in 0.42.3.

See [HQ.md](HQ.md#authority-rebind) for the rebind section in full.

## 0.42.1 → 0.42.2 — publish a registration on its own; provision holds archive candidates

**Read this first:**

- New verb: `bh hq publish-registration [--dry-run]` publishes only this incarnation's
  registration. It is the fix for a beadyard-bound `bh host adopt` that was refused
  `bound_registration_required`.
- `bh host provision` no longer updates the git workspace over repos it would leave as archive
  candidates unless you pass `--allow-archive`. It warns and exits 0 instead.
- Nothing else changes. No state moves, and no step is needed unless one of these applies to you.

**Who should act.** A host on `hq.route: api` whose adopt of a beadyard-bound hive is blocked on
`bound_registration_required` (an operator workstation, for example). Upgrade to 0.42.2, then:

1. Run `bh hq publish-registration --dry-run` and read the plan. It names the route and each
   call, and writes nothing.
2. Run `bh hq publish-registration`.
3. Run the adopt again.

### `bh hq publish-registration` publishes only the registration

`bh host provision --push` was the only way to publish the registration, and it runs every
provision step first, `git workspace update` included. Its help text said "publish only this
host's manifest to HQ", which was wrong. The help now says `--push` adds the final publish step
and narrows nothing; it still runs every provision step.

The new verb runs the `hq publish` step alone (the join first in a trusted fleet). It needs this
host's identity, its config and, on Git and SQL HQ, its committed `bh host init` manifest. It
runs no `git workspace update`, bead sync or adopt. No hive or bead store is a precondition,
and a broken one cannot block the publish (in a trusted fleet the join's advisory
writer-placement report reads the hives, and skips one it cannot read). The
`bound_registration_required` refusal
and the `no_current_grant` registration report now name this verb. See
[HQ.md](HQ.md) ("Publishing the registration on its own") for the details.

### `bh host provision` lists its workspace update and holds archive candidates

The `git workspace update` step now lists the repos it would clone and the repos on disk that the
provider list does not name, which it would leave as archive candidates. When there are archive
candidates it does not run: the step is skipped with a warning, and provision exits 0. Later
steps say the update did not run (bead sync, and verify, which no longer reports the host as
`usable`), and the command ends with a warning that names `--allow-archive`. Review the list,
then re-run with `--allow-archive` to update anyway.

A dry run computes the plan with `git workspace lock` in a temporary directory, so it needs
provider access (a token and the network). Offline, the step fails instead of printing "would
run". A plan that cannot be computed fails the step in a real run too.

### Wire release 2.38.0

Wire release 2.38.0 adds the optional `allow_archive` boolean to `host.provision`, and the
`bh hq publish-registration` verb. A caller that omits `allow_archive` is unchanged.

## 0.42.0 → 0.42.1 — the toolchain moves to Dolt 2.7.7

**Read this first:**

- By its version number 0.42.1 is a patch release, but it changes the Dolt the toolchain
  installs, and the recommended Dolt version, from 2.3.5 to 2.7.7.
- Before you move the toolchain on a host that runs an HQ server, follow
  [the HQ order below](#keep-an-hq-server-on-235-until-hq-service-and-every-sql-client-accept-277)
  and the HQ server note under [Move a host to 2.7.7](#move-a-host-to-277). This includes a
  toolchain upgrade that follows the `latest` branch, which advances when 0.42.1 is published.
- Dolt 2.7.7 was qualified on x86_64 Linux only.

The flake now installs Dolt 2.7.7 instead of 2.3.5, and the support statement changes with it:

> Beadhive supports Dolt 2.7.7, the version its toolchain pins, and recommends it. It was
> qualified on x86_64 Linux only: on arm64 Linux and on macOS on Apple silicon the toolchain
> installs 2.7.7, but nothing was run there. Dolt 2.3.5, the previous pin, is best effort: bh
> still accepts it, but it is no longer the version Beadhive is qualified on. Other versions are
> not supported. Do not use Dolt 2.4.0 through 2.4.2.

What was tested on 2.7.7, what was not, and what best effort means for 2.3.5 are in
[DOLT.md](DOLT.md#supported-dolt-version). In short: a hive's own server and bd's shared
server are recommended on 2.7.7; real S3 and AWS remotes, replicas of one hive on both versions
at once, bd 1.3.0 with 2.7.7, and arm64 Linux and macOS were not tested.

**Nothing moves by itself.** Upgrading `bh` does not change the Dolt on a host, and a running
`dolt sql-server` keeps the binary it started with. A host that stays on 2.3.5 keeps working.

### Keep an HQ server on 2.3.5 until hq-service and every SQL client accept 2.7.7

Three things read an HQ server's Dolt version, and each refuses one it does not accept:

- **hq-service** accepts exactly 2.3.5. A server on 2.7.7 makes it refuse every request
  (`observer_mismatch`), which is an HQ outage for every `hq.route: api` host.
- **`bh` 0.42.0 and earlier** accept exactly 2.3.5 at every HQ SQL identity check. Against a
  2.7.7 server they fail closed, for example with `HQ SQL principal, schema, branch or version
  mismatch`, and write nothing.
- **`bh` from 0.42.1 on** accepts 2.3.5 and 2.7.7.

The `bh` that reads HQ over SQL is any host with `hq.route: sql`, the operator host that
publishes authority, the SQL receiver, and whatever publishes the release catalog. Hosts with
`hq.route: api` reach HQ only through hq-service and do not read the server's version
themselves. Move in this order:

1. **hq-service** (its owner): accept 2.7.7 as an exact version next to 2.3.5 and keep refusing
   every other (`store/dolt.go`, the `doltVersion` constant and the check in `Head()`), run its
   CI and end-to-end tests on both versions (`.github/workflows/ci.yml`, `e2e/compose.yaml`,
   `e2e/systemd/run.sh`), and re-check on 2.7.7 the concurrency behaviour its design relies on.
   Deploy it while the server is still on 2.3.5.
2. **Every `bh` that reads that server over SQL**: upgrade to 0.42.1 or later. It still talks
   to the 2.3.5 server.
3. **The HQ server**: only now. Stop it, back up its data directory, move its `dolt` to 2.7.7,
   start it, and check that `SELECT dolt_version()` returns `2.7.7` and that hq-service and a
   `route: sql` host still read HQ.

Going back to 2.3.5 after step 3 needs no client change, because both versions are accepted
after steps 1 and 2. Going back worked for every case measured
([bh-6q7g3](spikes/bh-6q7g3-dolt-2.7.7-qualification.md#6-downgrade-to-235)), but restore
from the backup if the server does not start or the data looks wrong.

Hive servers are different: `bh` does not check the Dolt version of a hive's own server or of
bd's shared server, so a hive host can move before or after its `bh` is upgraded.

### Move a host to 2.7.7

On a Nix-managed host (installing `bh` alone does not move Dolt):

**A host that runs an HQ server:** check which binary the HQ `dolt sql-server` runs (on Linux,
`readlink -f /proc/<pid>/exe`). If it is the toolchain's `dolt` (what `~/.nix-profile/bin/dolt`
of the user that starts it resolves to), do not move this host's toolchain until the HQ order
above is complete, or first give the HQ server its own 2.3.5 binary at a fixed path in its
unit's `ExecStart` (the shipped `deploy/dolt/beadhive-dolt-hq.service.example` uses
`/usr/local/bin/dolt`). Otherwise, after the move, any restart of that server (a reboot, a crash,
a unit restart) starts 2.7.7, and hq-service refuses it. In step 5, restart hive servers only,
never the HQ server.

1. **Find the `dolt` you run.** Run `command -v dolt` and `dolt version`. If `command -v dolt`
   is not the toolchain's (`~/.nix-profile/bin/dolt`), for example a binary or symlink someone
   put in `~/.local/bin`, that copy is used instead of the toolchain's. Remove it once step 4
   shows the toolchain provides 2.7.7.
2. **Stop writers, then back up.** On Linux:
   - Stop what writes first: every `bd serve` (`bh host beads status --all`, then
     `bh host beads stop --hive <hive>`, or `bh host beads disable --hive <hive>` if the host
     daemon supervises it), and every agent and `bh work loop` on the host.
   - Push each remote-backed hive's store from its checkout with `bh bd dolt push`, not a raw
     `bd`. bh lets it through only on the host that may write that hive (on a cut-over hive, the
     writer; [BEADS-SYNC.md](BEADS-SYNC.md)); where it refuses, the writer's copy is the one to
     rely on, and this host's data is backed up by the copy below. Do not use
     `bh hive sync remotes` for this: it also pushes code branches.
   - Find every `dolt sql-server` on the host: `ps -eww -o pid=,args=` lists them (rows whose
     program is `dolt` followed by `sql-server`). For each, `readlink /proc/<pid>/cwd` is the
     data directory it serves. bd's shared server serves `~/.beads/shared-server/dolt` (or
     `$BEADS_SHARED_SERVER_DIR/dolt`); bd also starts one server per hydrated cache hive,
     serving from under bh's cache directory (`~/.beadhive/cache` by default). Skip the HQ
     server (above).
   - Stop each server you will move with `kill -TERM <pid>`. `bd dolt stop` refuses the shared
     server (bd treats it as external). Check that it exited: `kill -0 <pid>` must fail.
   - Copy each data directory, hidden directories included, to a new place, for example
     `cp -a ~/.beads/shared-server/dolt ~/shared-server-dolt-before-2.7.7`. Leave the copy
     unchanged.
3. **Move the toolchain.** As for `bd` 1.3.4: find the toolchain entry and its **Original flake
   URL** with `nix profile list`. For a channel branch, `nix profile upgrade <name>` once the
   channel carries 0.42.1 or later; for a commit or an earlier release tag,
   `nix profile remove <name>`, then `nix profile add github:beadhive/beadhive/<ref>#default`
   with a ref at 0.42.1 or later (the release tag is `v0.42.1`). The whole toolchain moves to
   what that ref pins.
4. **Check** that `dolt version` reports 2.7.7 and `bd version` reports 1.3.4. Use bd 1.3.4
   with Dolt 2.7.7: that is the pair that was tested.
5. **Start the hive servers again on 2.7.7, never the HQ server.** bd's shared server: run
   `bd dolt start` from one hive that uses it. bd 1.3.4 does not start a stopped shared server
   again by itself, and every hive on the host waits until it is back. For a cache hive's
   server, how bd starts it again was not checked here; afterwards, check what is running.
   Then start every `bd serve` you stopped (`bh host beads start --hive <hive>`, or
   `bh host beads enable --hive <hive>` if you disabled it,
   [BEADS-SERVICE.md](BEADS-SERVICE.md#recovery-when-start-is-refused)), and the agents and
   loops. For each `dolt sql-server` now running, `readlink -f /proc/<pid>/exe` shows the binary
   it runs: every hive server should show the 2.7.7 toolchain binary, the HQ server its 2.3.5
   one.
6. **Watch for errors** in the next writes and syncs. If a hive's replicas are on several
   hosts, move them close together: replicas of one hive on 2.3.5 and 2.7.7 at once were not
   tested (plain Dolt push and pull between the two versions were).

A host whose `dolt` does not come from the flake (for example Homebrew) is not moved by
0.42.1. Homebrew pins nothing, so its current `dolt` may be newer than 2.7.7, which is not
supported; check `dolt version`.

The central-server compose template now names `dolthub/dolt-sql-server:2.7.7`. An existing
`docker-compose.yml` is not rewritten; one that names `2.3.5` keeps working. To move it, stop
the server with `bh dolt down`, back up `DOLT_DATA_DIR` as in step 2, set
`image: dolthub/dolt-sql-server:2.7.7`, run `bh dolt up`, and check that
`docker exec beads-db dolt version` (`podman exec` for Podman) reports 2.7.7. A server started
from the 2.7.7 image has not been tested.

On 2.7.7 a login without `SUPER` cannot `SET GLOBAL` or `SET PERSIST`, so the globals
watchdog's `persist` probe run as such a login is refused before the read-only Dolt root is
consulted, and its pass no longer tests the root (bh-e4l83j, open). The shipped units
`deploy/dolt/beadhive-dolt-hq-watchdog.service.example` and
`deploy/dolt/beadhive-dolt-hive-watchdog.service.example` run `persist` as `--user watchdog`, a
login that should not hold `SUPER` (keep `SUPER` off every login but root): on a 2.7.7 server
their pass then says nothing about the root. Until that is
fixed, also run `root-check` as the server's user, as the units' comment says, for example
`sudo -u dolt /usr/bin/python3 /opt/beadhive/scripts/dolt_globals_watchdog.py root-check --root
/etc/beadhive/dolt-hive/root` (`/etc/beadhive/dolt-hq/root` for the HQ server), or run
`persist` as a `SUPER` login
([DOLT-SERVER-HARDENING.md](DOLT-SERVER-HARDENING.md#the-persist-check)).

## 0.41.0 → 0.42.0 — the Gas City runtime, checked plugin settings, a stricter writer fence

Most of this release is additive: the optional Gas City runtime package, checked settings for
third-party plugins, a seat manager for outside runtimes and new read-only verbs. Gas City is
never installed or started by `bh`: nothing changes until you install
`packages/beadhive-gascity` and set `work.runtime: gascity`. A few changes can stop something
that worked on 0.41.0, so check this list first.

### Check these before you upgrade

1. **A per-hive `plugins` block, in `fleet.yaml` or in a host's `config.yaml`.** Upgrade every
   host and service that reads the config before anyone adds `managed_repos[].plugins`: one such
   block makes the whole document invalid for a 0.41.0 `bh`. This includes a 0.41.0 `bh` that
   shares a `BH_HOME` with a newer one you are trying out
   ([details](#third-party-plugin-settings-upgrade-every-reader-before-a-per-hive-block)).
2. **Writes from a host that is not a cut-over hive's writer.** `bh bd create --json`, the MCP
   `bd_create` tool, `bh bd comments add`, `bh bd ready --claim` and a few others are now
   refused there, like `bh bd update` already was
   ([details](#the-writer-fence-covers-every-bd-write-through-bh)).
3. **`bh work loop` with no seat program installed** now exits 1 at startup instead of claiming
   a bead it cannot run ([details](#bh-work-loop-checks-the-seat-program-before-it-claims)).
4. **Scripts that read `stored_spec`** from `bh hq authority release-policy` output: the field is
   gone ([details](#release-policy-plans-proposed_spec-and-current_spec-replace-stored_spec)).
5. **Runtime authors:** re-run the conformance kit; a runtime that passed 0.41.0 can fail now
   ([details](#the-runtime-conformance-kit-is-stricter-a-runtime-that-passed-0410-may-now-fail)).
6. **Every existing bead store:** check it for wrong `is_blocked` flags, and do it before Gas
   City is pointed anywhere near it
   ([how](#wrong-is_blocked-flags-upstream-beads-7037-check-and-repair)).
7. **`hq.route: api` hosts that adopt a beadyard-bound hive:** publish the registration with
   `bh hq publish-registration` (from 0.42.2). Do not reach for `bh host provision --push` on
   an operator workstation: it runs the whole provision, `git workspace update` included
   ([details](#hqroute-api-hosts-publish-their-signed-registration-bh-igd1m)).

### Wrong `is_blocked` flags (upstream beads #7037): check and repair

`bd` stores whether each bead is blocked (`is_blocked`), and `bd ready` trusts that flag. Beads
upstream reports ([#7037](https://github.com/gastownhall/beads/issues/7037), in the bd 1.3.2 to
1.3.4 upgrade notes) that bd's migration 0059, first shipped in bd 1.3.0, can set the flag wrongly
on a Dolt older than 2.4.0 and on bd's embedded engine: blockedness spreads across
`relates-to`, `discovered-from`, `tracks` and other edges. A bead flagged wrongly is left out of
`bd ready` (and `bh work ready`, which wraps it), so ready work silently goes missing. Upstream
says this applies to a store that crossed migration 0059 under bd 1.3.0 or later, including any
store first created by bd 1.2.x or earlier. Beadhive supports Dolt 2.3.5 only, so such a store
is in scope. **No bd 1.3.x release repairs the flag by itself, and moving to bd 1.3.4 does not
either.** Gas City 1.5.1 does repair it, without asking
([below](#gas-city-runs-bd-recompute-blocked-by-itself)).

**Check (reads only).** The checks find beads flagged blocked **wrongly** (the #7037 damage);
they do not look for beads that should be blocked and are not. In the hive's checkout, paste
this block (needs `bd` and `jq`; works on embedded and server stores). It lists the open beads
that are neither ready nor blocked by an open blocker:

```sh
( set -uo pipefail
  command -v bd >/dev/null && command -v jq >/dev/null || { echo "needs bd and jq" >&2; exit 1; }
  tmp=$(mktemp -d) || exit 1
  trap 'rm -rf "$tmp"' EXIT
  ids='if type == "array" then .[].id else error("bd did not return a list") end'
  bd list --status open --json -n 0 | jq -r "$ids" | sort -u > "$tmp/open" || exit 1
  n=$(wc -l < "$tmp/open") || exit 1
  [ "$n" -gt 0 ] || { echo "read no open beads: wrong directory or store?" >&2; exit 1; }
  bd ready --json -n 0 | jq -r "$ids" > "$tmp/ready" || exit 1
  bd blocked --json | jq -r "$ids" > "$tmp/blocked" || exit 1
  sort -u "$tmp/ready" "$tmp/blocked" > "$tmp/seen" || exit 1
  comm -23 "$tmp/open" "$tmp/seen" > "$tmp/missing" || exit 1
  echo "checked $n open beads"
  if [ -s "$tmp/missing" ]; then
    echo "open beads that are neither ready nor blocked:"; cat "$tmp/missing"
  else
    echo "check ran: none found"
  fi
) || echo "CHECK FAILED: read the error above; this is not an all-clear" >&2
```

Only `checked N open beads` followed by `check ran: none found` is an all-clear; check that `N`
is about the number of open beads you expect. It prints `CHECK FAILED` when `bd` or `jq` is
missing or fails (for example with the Dolt server stopped), when an answer is not a list, and
when it read no open beads at all (a wrong directory or store, or a store with nothing open, where
there is nothing to check). Any id it lists is worth a look; a bead deferred to a later date is
listed too.

On a store in server mode (a hive's own `bd` server), this lists every bead that is flagged
blocked but has no open blocker and no flagged parent:

```sh
bd --readonly sql "SELECT i.id, i.status, i.title FROM issues i
  WHERE i.is_blocked = 1 AND i.status NOT IN ('closed', 'pinned')
    AND NOT EXISTS (SELECT 1 FROM dependencies d
      WHERE d.issue_id = i.id AND d.type IN ('blocks', 'conditional-blocks', 'waits-for')
        AND (d.depends_on_issue_id IS NULL OR EXISTS (SELECT 1 FROM issues b
          WHERE b.id = d.depends_on_issue_id AND b.status NOT IN ('closed', 'pinned'))))
    AND NOT EXISTS (SELECT 1 FROM dependencies p JOIN issues pa ON pa.id = p.depends_on_issue_id
      WHERE p.issue_id = i.id AND p.type = 'parent-child' AND pa.is_blocked = 1)"
```

Paste only this one `SELECT`. `--readonly` is not a full guard: on bd 1.3.0 a query with a second,
writing statement after a `SELECT` still wrote (bd 1.3.4 refused it). bd 1.3.4 answers `'bd sql'
is not yet supported in embedded mode` on an embedded store; use the first check there. Run both
checks with `bd` itself, not `bh bd`.

A **two-store hive** has a second bd store, the public one, at `stores.public.path`; run the
checks in that directory too. Whether a repair there survives its next sync from GitHub was not
tested.

**Repair (writes to the store).** `bd recompute-blocked` recomputes the flag for every bead and
wisp from the dependency graph and commits the result as one Dolt commit (`bd: recompute
is_blocked (full)`). It cannot be undone except from a backup or the store's history. Do it on
the hive's writer host itself, in its own checkout, not through a checkout that forwards writes
to another host (review found that one reports success while changing nothing). None of these
steps pulls or pushes, but bd can push on its own (step 1).

1. **Make sure bd will not publish the repair by itself.** With `dolt.auto-push` on, bd pushes
   the store to its Dolt remote after a commit, the repair's included (it is off by default).
   Paste this block in the hive's checkout; go on only if it prints `auto-push is off: go on`:

   ```sh
   ( set -uo pipefail
     stop() { echo "STOP: $*" >&2; exit 1; }
     command -v bd >/dev/null && command -v jq >/dev/null || stop "needs bd and jq"
     bd dolt status >/dev/null 2>&1 || stop "bd dolt status failed: no store here, or it cannot be reached"
     get=$(bd config get dolt.auto-push 2>/dev/null) || stop "bd config get failed"
     case "$get" in
       false | "dolt.auto-push (not set in config.yaml)") ;;
       *) stop "dolt.auto-push reads: $get" ;;
     esac
     show=$(bd config show --json 2>/dev/null) || stop "bd config show failed"
     set_in=$(printf '%s\n' "$show" | jq -r 'if type == "array" then
         [.[] | select(.key == "dolt.auto-push" and .value != "false") | .source] | join(", ")
       else error("not a list") end') || stop "cannot read bd config show"
     [ -z "$set_in" ] || stop "dolt.auto-push is set in: $set_in"
     echo "auto-push is off: go on"
   ) || echo "AUTO-PUSH CHECK FAILED: do not repair; ask the operator" >&2
   ```

   `dolt.auto-push-interval` only spaces pushes out, so the block ignores it. It reads the
   effective setting (`bd config get`, which honours the store's
   `.beads/config.yaml`, your user config `~/.config/bd/config.yaml` and the `BD_DOLT_AUTO_PUSH`
   environment variable) and also refuses a value stored in the database. Anything else, an
   error or an answer it does not expect, prints `AUTO-PUSH CHECK FAILED`. Then stop and ask the
   operator; do not change the setting yourself.
2. **Look for uncommitted changes, before anything commits them:** `bd diff HEAD WORKING`
   (embedded and server mode). If it lists any bead, stop and find out where the change came
   from before anything else touches the store: a `bd dolt pull` commits such changes first,
   bh's own managed pushes commit them before they push, and the repair refuses while they are
   there (`is_blocked recompute needs a clean working set: commit or discard pending changes to
   issues first`). Commit them with `bd dolt commit` only once you know they belong in the store.
   On a disposable server store, a plain `bd dep add` had left such a change.
3. **Back it up:** `bh backup snapshot --hive <hive>` takes a snapshot and restores it into a
   scratch database to check it before it reports success. It needs disk space: on this
   project's hive Dolt kept a scratch copy of about 2.6 GB afterwards.
4. **Repair.** The `bh bd` passthrough is off by default, so enable it for this one command:
   `BH_BD_PASS_ENABLED=1 bh bd recompute-blocked --json`. Nothing stays switched on afterwards (if
   you enabled it in config instead, with `passthrough.bd_enabled`, unset that key again). bh
   treats `recompute-blocked` as a write, so the writer fence applies. It prints
   `{"rows_corrected": N, ...}`; a second run prints 0.
5. **Check again** with the checks above.

**Leave the repair unpublished.** It is a local commit, and `bd ready` on this store is right at
once. Do not run a push command for it: it goes out with the hive's normal publishing. If it must
go out now, or you do not know how the hive publishes, stop and ask the operator. In particular,
**do not run `bh hive sync remotes` for this: it also pushes every branch of the hive's git clone
that is ahead of its upstream, code included.** A review checked leaving the repair unpublished
on two embedded clones of one store (a later pull was clean); server mode, two hosts that each
repair, and Gas City's own recompute meeting this repair were not tested.

`rows_corrected` can be larger than what the checks listed: it also counts flags the checks do
not look for, and in server mode a flag that a recent write left uncommitted.

What was verified, on 2026-11-28 and 2026-11-29, on disposable stores only (an embedded store,
and a server store on a private Dolt 2.3.5 server), with bd 1.3.4 from the toolchain pin (and the
repair once more with bd 1.3.0): flags set wrong by hand hid those beads from `bd ready`; both
checks above, pasted from this page, listed exactly them; `bd recompute-blocked --json` reported
the number set wrong, then 0; the checks then printed `check ran: none found` and `(0 rows)`, and
`bd ready` listed the beads again. The first check printed `CHECK FAILED` with the server
stopped, with no `jq` on `PATH`, with a `jq` that fails, on an empty store, and with a `bd`
that answered `[]` or nothing. `--readonly` refused an `UPDATE` and
`recompute-blocked` on bd 1.3.4. `bd diff HEAD WORKING` listed an uncommitted change in both
modes, and a `bd dolt pull` committed such a change before pulling. `bh bd recompute-blocked
--json` was refused with the passthrough off and ran with `BH_BD_PASS_ENABLED=1`, on a disposable
embedded store that is not a registered hive (so no fence applied), from a scratch `BH_HOME` with
the setup check skipped. With `dolt.auto-push` on and a local `file://` Dolt remote, bd pushed by
itself after a write (bd 1.3.4; a review saw the same after `recompute-blocked` on bd 1.3.0 and
1.3.4). The auto-push check, pasted from this page, printed `auto-push is off: go on` with the
setting unset, `false` in `.beads/config.yaml`, `BD_DOLT_AUTO_PUSH=false`, and unset on bd 1.3.0
and in server mode; it printed `AUTO-PUSH CHECK FAILED` with `true` in `.beads/config.yaml` (bd
1.3.4 and 1.3.0, embedded and server mode), in `~/.config/bd/config.yaml`, in
`BD_DOLT_AUTO_PUSH` and in the database, and when no store was found, `bd` failed, `jq` was
missing or the Dolt server was stopped. `BEADS_DOLT_AUTO_PUSH=true` neither made bd push nor
stopped the check. **Not verified:** the migration damage itself (it needs a store older than bd
1.3.0), any live or registered hive, a two-store hive and wisps.

### The Gas City runtime (`packages/beadhive-gascity`)

An optional runtime for `bh work loop`: with `work.runtime: gascity`, a
[Gas City](https://github.com/gastownhall/gascity) city hosts each seat the loop schedules, one
gc session per turn. The loop still claims, harvests, records causes, resolves gates and
merges. Everything a tester needs is in the
[package README](../packages/beadhive-gascity/README.md) and the
[integration guide](RUNTIME-INTEGRATION.md#the-gas-city-runtime-beadhive-gascity); read them
before you start. In short:

- **What it is.** A first, functional loop, not a validated integration. **tmux only**: every
  other gc session provider is refused before a claim.
- **What it was tested with.** Gas City 1.5.1 (build 4f698fe2), tmux 3.8, Dolt 2.3.5, bd 1.3.0
  and bd 1.3.4, in an offline Linux sandbox, with stand-in seats. It never ran a real model, and
  never ran against a real Gas City instance or a real hive. Other gc versions are untested.
- **Installing it.** It is not on PyPI, and installing `beadhive` alone does not give you the
  runtime. Install it into the same environment as `bh`, from the release tag's subdirectory
  or from a wheel; it needs `beadhive` 0.42.0 or later (this release), and refuses to resolve
  against an older one. The README has the commands and what was and was not run.
- **Trying it beside an installed older `bh` needs its own `BH_HOME`.** A separate uv tool
  directory separates only the program: both read the same `config.yaml`. Setting
  `work.runtime: gascity` at the top level there switches every hive on the host, and makes a
  0.41.0 `bh config validate` fail; a per-hive `plugins` block breaks every 0.41.0 command we
  tried. The README's "Try it beside your installed bh" says what else to keep apart and
  how to undo the settings before you go back to the older `bh`.
- **gc writes to bead stores by itself** (next section). Use a disposable city, never add a
  hive's repository to a city as a rig, and never point a city at a hive's Dolt server.
- **Keep credentials out of Dolt remote URLs**, including the git `origin` of anything you add
  as a rig: gc and bd can commit the URL, token included, into history that is pushed. See
  [the integration guide](RUNTIME-INTEGRATION.md#gas-city-keep-credentials-out-of-dolt-remote-urls)
  for what to use instead and what to do if a URL already held a token.
- **The spool holds the seat's environment.** `<spool>/<alias>.json` (owner-only) carries every
  `BH_*`, `BEADS_*`, `BD_*`, `DOLT_*` and `GIT_*` variable of the loop, so a password in one of
  them is written to disk while the turn runs, and afterwards in two cases the README names.
- **Turns that never start** end after `plugins.gascity.start_timeout` (300 s by default) with
  the reason on the bead's cause event.
- **Some turns stay in flight on purpose.** If the session program started but its manager died
  before it took its lock, and the runtime cannot prove that process is gone, the turn is never
  ended, with the wall-time cap on or off. That is so mainly when the loop runs on a host that is
  **not Linux** (no `/proc`), or on another host or pid namespace than the panes. The bead stays
  `in_progress` with its claim heartbeated. The section "A turn that stays in flight on purpose"
  of the [package README](../packages/beadhive-gascity/README.md) says how to recognise one and
  gives a checked manual recovery.
- **Turning it off** (and deleting the spool files that may still hold the environment) is in
  the section "Turn it off" of the [package README](../packages/beadhive-gascity/README.md).

#### Gas City runs `bd recompute-blocked` by itself

Read from Gas City's source at the tested build (4f698fe2): gc 1.5.1 runs `bd recompute-blocked`
on `gc start` (and its supervisor) for each Dolt-backed bd scope it classifies as its own, and on
`gc rig add` for the added rig. It does so once per scope whenever the scope's bd config key
`custom.gascity.blocked_repair_bd_version` does not name the running bd version, then writes that
key. There is no prompt and no switch for the repair alone; `gc start --dry-run` skips it. By the
source, it leaves out external Dolt endpoints, externally bound storage, direct upstreams that bd
owns and non-bd providers, and skips a scope it cannot classify. In the sandbox it was seen only
on `gc rig add`, correcting 0 rows. How gc would classify a hive on bh's shared Dolt server was
**not tested**.

So pointing gc at an existing store can write to it with no separate step. The runtime itself
never runs `gc start` or `gc rig add`. Before you start a city that can see a real store, check
and back it up as in [the section above](#wrong-is_blocked-flags-upstream-beads-7037-check-and-repair),
and test on a copy. On a host that has already run gc 1.5.1, a gc log line `recomputed is_blocked
for <scope> under bd <version>: N rows corrected` or a `beads.blocked.recomputed` event shows
that it ran and how many rows it changed.

### Third-party plugin settings: upgrade every reader before a per-hive block

A plugin can now be configured per hive as well as per host, and its values are checked
([CONFIGURATION.md](CONFIGURATION.md#third-party-plugin-settings)):

- `managed_repos[].plugins.<id>` is accepted, merged over the top-level `plugins.<id>` block.
  Built-in plugin ids are refused there.
- A package declares a JSON Schema for its block in a `beadhive.plugin_settings` entry point named
  after its id. `bh config set`, `bh config validate` and publishing the fleet config to HQ judge
  the block against it; loading the config never does. A refusal names the key, never the value.
- Runtime packages read their merged block through `beadhive.runtime.plugin_settings()`.

**Upgrade every host and service that reads the config before anyone adds a
`managed_repos[].plugins` block.** To a `bh` without this feature (0.41.0 included), one such
block on one hive makes the whole document invalid. In `fleet.yaml`, config load fails with
`fleet document invalid at managed_repos.<item>: schema_additionalProperties`, so commands that
load it, such as `bh config validate` and `bh hive list`, exit 1, and HQ's validation of that
`fleet.yaml` refuses it. The same block in a host's own `config.yaml` fails a 0.41.0 `bh` on that
host the same way (`host document invalid at managed_repos.<item>: ...`; reproduced on
2026-11-29 with `bh config validate` and `bh hive list` from the PyPI 0.41.0 wheel against a
scratch `BH_HOME`). A top-level `plugins.<id>` block was already accepted. The fleet effects and
how each was checked are in [CONFIGURATION.md](CONFIGURATION.md#third-party-plugin-settings).

**Naming a plugin runs its code.** When a config has a `plugins.<id>` block, `bh config set`,
`bh config validate`, publishing the fleet config and the other operations that judge the block
import the `beadhive.plugin_settings` entry point of that name from any installed package and
call it, with your permissions. `plugin_kernel.allow_external_entry_points: false` (the default)
does not stop that, and neither does `plugin_kernel.enabled.<id>: false`; uninstalling the
package does. Install only plugin packages you trust.

The config schema packaged in the wheel (contract release 2.0.0) gains the optional per-hive key.
The config schemas in the published wire releases (`docs/schemas/wire/`, up to 2.37.0) do not
change, so an outside validator that uses one of them refuses such a block.

### The writer fence covers every bd write through bh

On a **cut-over** hive (its data carries `bh_writer`), every bd write is the writer frame's
alone, and `bh` now refuses each of these on any other host, as it already refused `bh bd
update` ([BEADS-SYNC.md](BEADS-SYNC.md), [ONBOARDING.md](ONBOARDING.md)):

- `bh bd create`, top-level ones included, `bh bd create --json <file>` (judged on each bead's
  own arguments, so a `parent` inside the payload counts) and the MCP `bd_create` tool. Before,
  `create --json` and MCP `bd_create` created beads from a non-writer host;
- `bh bd comments add`, `bh bd ready --claim` (and `bh work ready --claim`) and `bh bd duplicates
  --auto-merge`;
- any `bh bd` call with a flag before the verb that is not one of bd 1.3.0's global flags. It is
  treated as a write. Known boolean flags such as `--json` or `--readonly` keep a read a read.

File into a cut-over hive from its writer frame. A legacy, lease-gated hive keeps its intake tier
for parentless creates.

The refusal now also names the writer's incarnation state (`active`, `retired` or `unknown`) and
the command that recovers it, and no longer suggests `--force`. It reads HQ once for that, after
the decision and without changing it, and that read is time-bounded.

`bh host lease adopt --force` (also `bh host adopt --force`) is now refused at once on
`hq.route: api`, where hq-service refuses every forced lease request: retire or quarantine the
dead holder (`bh host frame-retire` or `bh host quarantine`, plan then apply) and adopt without
`--force`. On Git and SQL HQ, `--force` now reaches the takeover path instead of failing with
`placement moved since it was read` ([HQ.md](HQ.md)).

### `bh work loop` checks the seat program before it claims

`work.dispatch.seat_command` defaults to `bh-{role}`, and the `beadhive` package installs no
`bh-<role>` program (seat programs come from `beadhive/baml-harness`). Before, a loop claimed the
bead and then died on the spawn. Now, under `work.runtime: local`, `bh work loop` checks the
command's first word on the seat's `PATH` for every role before its first pass and **exits 1**
if one is missing; before each claim and spawn it halts with no bead written
(`launch_refused` in the pass report). `bh hive ready` warns about it. Install the seat programs
or set `work.dispatch.seat_command` before you start a loop. A program path relative to the
bead's worktree is judged only at launch.

### Release-policy plans: `proposed_spec` and `current_spec` replace `stored_spec`

`bh hq authority release-policy plan` and `apply` no longer print `stored_spec`. It held the
requested `--spec` after normalising, and next to `previous_policy: null` it read as "already
set". They now print:

- `proposed_spec`: your `--spec`, normalised, which is what `apply` publishes (it was
  `stored_spec`). `null` means the plan drops the policy.
- `current_spec`: the spec the grant holds now (on `apply`, before the publication). `null`
  means no release policy. On `hq.route: api` it is read from the verified authority at the
  plan's head; when that read fails it is `"unknown"`, with `current_spec_unknown_reason`.

A script that read `stored_spec` should read `proposed_spec`. The plan digest and the signed
record do not change ([runbook](design/frame-release-upgrade-runbook.md)).

### `hq.route: api` hosts publish their signed registration (bh-igd1m)

- **Registration on `api` (bh-igd1m).** A beadyard-bound `bh host adopt` needs this
  incarnation's signed registration at hq-service; without it the adopt is refused
  `bound_registration_required`. On `hq.route: api` the registration is now published to
  `POST /registrations` (after the join in a trusted fleet, on its own in a signed one), as the
  SQL route always did.
  - **From 0.42.2, run `bh hq publish-registration`** when an adopt is refused
    `bound_registration_required` (preview it with `--dry-run`), then adopt again. It publishes
    only the registration and needs only this host's identity, config and, on Git and SQL HQ,
    its `bh host init` manifest. It runs no `git workspace update`, bead sync or adopt, and a
    broken hive store cannot block it. The refusal now names this command.
  - **On 0.42.0 and 0.42.1** the only way to publish it is the `hq publish` step of
    `bh host provision --role <role> --push`. Despite its old help text ("publish only this
    host's manifest"), `--push` does not narrow the run: every provision step runs first,
    including `git workspace update`. On a host whose workspace holds repos the provider list
    does not name (an operator workstation), run `bh host provision --role <role> --push
    --dry-run` first and stop if `git workspace update` is planned. From 0.42.2 that step lists
    the repos it would clone and those it would leave as archive candidates, and does not run
    over archive candidates without `--allow-archive`.

  The publication says whether this run published the registration and, if not, why:
  - `evidence_conflict`: hq-service already holds a registration for this incarnation (one per
    incarnation). bh cannot read it. If the adopt is still refused, check that the committed
    `hosts/<host_id>.yaml` names exactly the grant's `desired.release` and caps; only a new
    incarnation (epoch) can register again.
  - `no_current_grant` (trusted fleet): the frame is not admitted yet; publish again after
    admission. In a signed fleet this is a failure.
- **The committed manifest names the reference release.** hq-service compares the registration
  with the committed manifest and with `desired.release` exactly, whatever the
  `release_policy` (frame-release-range ADR, section 4: in-range upgrades never rewrite the
  committed manifest). A committed manifest rewritten to an in-range release is refused
  `desired_mismatch`; restore the reference release in it through the operator's manifest
  publication.
- The frame's Gateway binding needs scope `lifecycle:registration`.

The adopt also needed a server fix: hq-service `fa5b3d0` (`ReadHiveLease` decodes the stored
`{authority, lease}` wrapper), which hq-service's tags v0.1.5 and v0.1.6 contain. bh's
registration tests replay one run recorded against hq-service v0.1.6. An api-route adopt
against a fixed hq-service was not run end to end with this release.

### The runtime conformance kit is stricter: a runtime that passed 0.41.0 may now fail

Only authors who run `beadhive.runtime.conformance` are affected; no host or hive state changes.

In 0.41.0 the kit's stand-in seat wrote its own `bh.outcome.<session_id>` record as well as
printing its `SeatRun`. A real seat only prints, so a runtime that sent the seat's stdout to
`/dev/null` and recorded nothing was reported `GO`. **Re-run the kit.** What changed
(bh-o5yfb; details in [WORK.md](WORK.md#the-conformance-kit--beadhiveruntimeconformance)):

- **The stand-in only prints.** Your runtime gets the result recorded itself: hold the pipe and
  classify stdout, or capture it and store it through the outcome sink
  (`env.hive.record_outcome(bead_id, session_id, stdout)` in the kit) once the seat ends, even
  when it printed nothing. Otherwise `observe()` stays `running` and the checks fail as
  `observe-transitions`. This includes a runtime whose production path is
  `bh role --outcome-sink bead`: its kit adapter must do the capture and the record, because
  `bh role` cannot run in the kit's unregistered workspace. `LocalRuntime` needs no change.
- **Three new checks**, nine in all. `verdict_comes_from_the_seat`: a `blocked` seat that exits 0
  is `blocked`, and a silent exit 0 is not `done`. `crashed_seat_nonzero_exit` and
  `crashed_seat_signal` (the new `crashed-seat` invariant, GC-fixable): a seat that crashes
  without printing ends terminal and not `done`. Each also fails a lifecycle write made only
  after the turn is released.
- **Factories** are called by those checks with an env whose `seat_command` ends with
  `--conformance-turn <turn>`. Launch the command of the env you are given; a factory that caches
  the first `seat_command` fails.
- **Custom `DisposableHive` implementations: the `seat_command()` contract changed**, though no
  method signature did. A seat of your own must now record nothing and honor
  `--conformance-turn` (before, it had to record). One that still records, or ignores the flag,
  makes the run invalid: the runner finds it before any check, reports only
  `hive_seat_contract` (`HiveContractError`, class `hive-side`), gives the verdict
  `INVALID RUN` and exits 1. That says nothing about the runtime; fix the hive and re-run.
  Under pytest the checks that verify the seat raise `HiveContractError`, which voids the whole
  suite run. A hive that reuses the kit's `FileHive` / `BdHive` seat command needs no change.
- `scrubbed_env` moved from `conformance.seat` to `conformance.bdhive`, and `seat.write_outcome`,
  `seat.write_outcome_bd` and the seat's `--bd-store` option are gone. None was exported by the
  package. `record_outcome` on `FileHive` and `BdHive` behaves as before.

### The managed toolchain moves to `bd` 1.3.4 (bh-8vbci)

The flake now installs `bd` 1.3.4 instead of 1.3.0. **1.3.0 remains supported**: the floor for
claiming, the release channel minimum and the fence canary ranges are unchanged, so a host that
does not move keeps working. The qualification (bh-tc117) found no schema change between the two,
and on disposable external-server stores 1.3.0 kept reading and writing a store that 1.3.4 had
created or written.

To move a Nix-managed host (installing `bh` alone does not move `bd`):

**From 0.42.1 the toolchain also installs Dolt 2.7.7.** These steps move the whole toolchain,
so on a channel branch that carries 0.42.1 or later, or with such a ref, they move Dolt too.
On a host that runs an HQ server, read
[the 0.42.1 note](#0420--0421--the-toolchain-moves-to-dolt-277) before you start. The
`v0.42.0` tag keeps Dolt 2.3.5.

1. Find the toolchain entry and its **Original flake URL** with `nix profile list`.
2. If that URL is a channel branch (`latest`, `stable`), run `nix profile upgrade <name>` once
   the channel carries 0.42.0 or later. If it names a commit or an earlier release tag, an
   upgrade stays on that revision: `nix profile remove <name>`, then
   `nix profile add github:beadhive/beadhive/<ref>#default` with a ref at 0.42.0 or later.
   Either way the whole flake toolchain moves to what that ref pins, not only `bd`.
3. Check that `bd version` reports 1.3.4.
4. Restart every running `bd serve`: it keeps executing the old binary until then.
   `bh host beads status --all` lists them. For each, run
   `bh host beads stop --hive <hive>` and `bh host beads start --hive <hive>`. If `stop` says
   the host daemon supervises the service, use `bh host beads disable --hive <hive>` and then
   `bh host beads enable --hive <hive>`
   ([BEADS-SERVICE.md](BEADS-SERVICE.md#recovery-when-start-is-refused)).

A host whose `bd` does not come from the flake (for example Homebrew) is not moved by this change.

**Moving does not repair stored `is_blocked` flags.** See
[Wrong `is_blocked` flags](#wrong-is_blocked-flags-upstream-beads-7037-check-and-repair) for how
to check a store and repair it.

### bh no longer advises installing `bd` from HEAD (bh-zl3br)

Earlier setup messages, install docs and the `Brewfile` pointed at a HEAD build of `bd`,
because no tagged release then carried the fix for the `bd dolt pull` hang (beads#4770). Now
use a **released** `bd` 1.3.x (1.3.0 or newer). The managed toolchain pins one (see above). A
HEAD build follows upstream's main branch, so nothing fixes which Dolt it needs or which
schema it writes.

The `Dolt` module each release tag's `go.mod` pins, compared with Dolt v2.2.0, where the fix
landed (checked 2026-11-28):

| `bd` release tags | Carries the Dolt pull fix |
|---|---|
| 1.1.0, 1.1.1, 1.1.2, 1.2.2 | no |
| 1.2.0, 1.2.1 | yes, but below bh's floor, and upstream superseded both with 1.2.2 |
| 1.3.0, 1.3.1, 1.3.2, 1.3.3, 1.3.4 | yes |

This shows which Dolt code each release pins. The hang itself was not reproduced again on
these releases. `bh setup check` and `bh doctor` now also warn about `bd` 1.2.2.

**If your `bd` is older than 1.3.0:** before you install a newer one, push your remote-backed
stores (for a hive bh manages, ask the operator how it publishes; do not run
`bh hive sync remotes` for this, as it also pushes code branches) and back up with the `bd` you
have now. Read the
[beads 1.3.0 upgrade notes](https://github.com/gastownhall/beads/blob/v1.3.0/CHANGELOG.md):
the new binary can migrate a store's schema, and older binaries then refuse it. That migration
is where wrong `is_blocked` flags come from, so
[check the store](#wrong-is_blocked-flags-upstream-beads-7037-check-and-repair) afterwards.

**If you have a HEAD build** (`brew "beads", args: ["HEAD"]` before this change): check
`bd version`, and back up each store before you change the binary. A HEAD build may have moved
a store to a schema that a release cannot open, so do not assume you can go back. Changing the
`Brewfile` does not by itself change what is installed, so check `bd version` again afterwards.
bh cannot judge a HEAD build from its version, so it does not warn about one.

**Homebrew does not pin either tool.** `brew "beads"` and `brew "dolt"` follow Homebrew's
current stable releases, and `brew bundle` may upgrade them. Check `bd version` afterwards, and
compare `dolt version` with the [supported Dolt version](DOLT.md#supported-dolt-version).

### The supported Dolt version (bh-ejw2v)

Beadhive supports Dolt 2.3.5, the version its toolchain pins. Other versions are not yet
supported. Do not use Dolt 2.4.0 through 2.4.2.

On a host whose `dolt` does not come from the flake (for example Homebrew), check
`dolt version`.

bh's HQ SQL route still accepts exactly Dolt 2.3.5 and refuses any other server version;
this release only moved that check into one place.

### The central-server template names Dolt 2.3.5 (bh-ya8hk)

The compose template for the [optional central server](DOLT.md#the-optional-central-server)
(`bh dolt up`) now runs `dolthub/dolt-sql-server:2.3.5` instead of `latest`. The message `bh
setup check` prints for an old `bd` now names Dolt 2.3.5 too, instead of any server from 2.2.0.
Hives do not use the central server; `bd`'s own shared server is a separate thing and this
change does not touch it. We have not started a server from the 2.3.5 image: we checked that
the tag exists, and read its image metadata and the upstream 2.3.5 entrypoint script.

**Upgrading `bh` does not change an existing `docker-compose.yml`.** `bh` writes it to
`~/.beadhive/` (or `$BH_HOME`) only when it is missing. Do not use `bh config init --force` to
refresh it: that also overwrites `config.yaml`, `docker-compose.otel.yml` and `.env.example`.

You have nothing to do if you have no such file or it already names 2.3.5. If you have the
file but never started the server, change only the `image:` line. If you have run the server,
a copy that names `latest` may have run a Dolt **newer** than 2.3.5 on your data, so this move
can be a downgrade. **It is not known to be safe for your data.** In this order:

1. **Check the version, before you edit the file or pull any image.** With the container
   running, use `docker exec beads-db dolt version` (`podman exec` for Podman). Write the
   result down. It is the version in that container now, not proof that no newer one ever
   wrote the data. If there is no running container, do not start one from `latest` to find
   out: that can run a different version on your data. If you cannot tell which versions wrote
   the data, assume one of them was newer than 2.3.5.
2. **Stop the server** with `bh dolt down`.
3. **Back up the whole data directory** while the server is stopped. It is `DOLT_DATA_DIR`
   from `~/.beadhive/.env`; the default, `./.dolt-data`, is `.dolt-data` beside the compose
   file. Copy everything, hidden directories included, to a new place, for example
   `cp -a ~/.beadhive/.dolt-data ~/dolt-data-before-2.3.5`. The files may belong to root, so
   you may need `sudo`. Check that the copy is complete, and leave it unchanged.
4. **Decide whether to go on.** What we know about going back to 2.3.5 comes from one test
   ([bh-2uwj1](spikes/bh-2uwj1-dolt-latest-stable.md#5-downgrade-can-235-open-what-277-wrote)):
   the 2.3.5 binary opened throwaway stores that 2.7.7 had written, including after a 2.7.7
   `dolt gc`, a `bd` 1.3.4 server-mode store and a Gas City city, and the checks it ran
   passed. It did **not** cover any other newer version (2.4.x included), `dolt archive` chunk
   files, a journal left half-written by a crash, remotes or backups pushed by 2.7.7, or
   stores older than that test. It did not use this container image, and it does not report on
   the users and grants of an existing server.
5. **Edit one line.** In your `docker-compose.yml`, set
   `image: dolthub/dolt-sql-server:2.3.5`. Keep the rest of your file.
6. **Start and verify.** Run `bh dolt up`, check that `docker exec beads-db dolt version`
   reports 2.3.5, and check your databases, the data you rely on and the login your clients
   use. A server that starts does not show that all the data reads correctly.

If it does not start or the data looks wrong, run `bh dolt down` and stop there. Move the data
directory aside, put a copy of your backup in its place with `cp -a`, and keep the original
backup. We have no tested way to carry such data to 2.3.5; report the problem.

### Other new verbs and changed output

- **`bh host release-check <version|digest> [--digest D] [--json]`** (new, read-only): asks
  whether this frame's grant would admit a release before you switch to it. Exit 0 admitted,
  1 refused, 3 undetermined; it publishes nothing
  ([FRAME-FLEET-MEMBERSHIP.md](FRAME-FLEET-MEMBERSHIP.md#ask-before-switching-bh-host-release-check)).
  The operation catalog gains it as wire release 2.37.0.
- **`bh hq authority status`** also prints `signed`, `signature_status` and
  `signer_fingerprint`. `signed` is true only when the head's operator signature verified
  against the host-pinned key, in trusted mode too ([HQ.md](HQ.md)).
- **Writer placements left behind.** A frame join reports every hive whose writer placement is
  still on an earlier incarnation of the same frame (`writer_placements` in its JSON, a warning
  on stderr), and `frame-retire` plan, check and apply warn when the incarnation still holds one,
  each naming the adopt that moves it. Nothing is refused or written
  ([FRAME-FLEET-MEMBERSHIP.md](FRAME-FLEET-MEMBERSHIP.md)).
- **The heartbeat sender** (`renew`, `renew --loop`, `conformance`) now prints the failure's
  class, a secret-free message, the refusal code and each cause instead of one generic line.
  Exit codes are unchanged; a script that matched the old fixed text needs a look.
- **Outside runtimes** get a seat manager, `python -m beadhive.runtime.manager`, with
  `beadhive.runtime.manager.command()`, `observe()`, `check_launch()` and `hive_dir()`, and an
  optional runtime capability `check_launch(role)` that the loop calls before a claim
  ([RUNTIME-INTEGRATION.md](RUNTIME-INTEGRATION.md#the-seat-manager-run-a-loop-scheduled-seat-on-your-host)).

### Platforms

The `beadhive` wheel is pure Python. The Nix packages for aarch64-linux and aarch64-darwin and
the linux/arm64 container image were **not built** in this release cycle, so nothing is claimed
for them. What was built, on x86_64 Linux at commit `e5bb47bb` (before the Gas City work landed),
was the flake's x86_64-linux `beads` 1.3.4 package and the linux/amd64 `core` and `agent` images
(not run, not published). That image installs `bh` 0.7.1 from PyPI, not this release. The release
workflow builds no container images.

## 0.40.5 → 0.41.0 — a pluggable runtime seam, a hard `bd` floor, `hq.path`

0.41.0 is mostly additive: the runtime seam (Gas City integration, see
[RUNTIME-INTEGRATION.md](RUNTIME-INTEGRATION.md)) and a handful of config keys. Nothing changes on
a host that sets none of the new keys, with one exception: the `bd` floor below.

### Action required

- **`bd` 1.3.0 or newer is now a hard floor for claiming (bh-rwjxt).** `bd update --claim` is an
  atomic compare-and-set only from bd 1.3.0, and bh relies on that to lose a race cleanly. On an
  older `bd`, `bh work claim` and the loop's claim route now refuse by name
  (`bd <found> is too old to claim beads safely ... Upgrade bd to 1.3.0 or later`) where they
  previously proceeded. Upgrade `bd` on every host that claims beads. Any version that is
  not a plain tagged release passes the floor: a dev, `HEAD`, rc, pre or `.dev` build (for
  example `1.1.0 (dev)` or `HEAD-af076b6`), or no `bd` on `PATH`. A plain tagged release below
  1.3.0 is refused. Verified against `MIN_ATOMIC_CLAIM_BD` and `require_atomic_claim` in
  `src/beadhive/bd_floor.py` and `tagged_release` in `src/beadhive/bd_version.py`, called from
  `work_lifecycle.py` (the lease `acquire` and the `claim` verb's `BdTooOldError` handler).

### What is new (all opt-in)

- **`work.runtime` is syntax-only at config load, strict at use.** Config load only checks that
  the value is a well-formed name; it no longer consults the registry, so a hive that names a
  plugin runtime still loads on a host without the package. The registry check, which loads the
  entry point, runs in `bh work loop`, `bh config set`, `bh config validate`, `bh hive ready` and
  `bh doctor`, and an unregistered name fails closed there. Verified against
  [CONFIGURATION.md](CONFIGURATION.md#workruntime--what-wakes-the-lifecycle) and the registry in
  `src/beadhive/runtime/`.
- **`beadhive.runtimes` entry points and per-hive `work.runtime`.** A package registers a runtime
  by declaring an entry point in the `beadhive.runtimes` group whose name is the `work.runtime`
  value; `bh` imports only the entry point named by the value. Select it per hive
  (`managed_repos[].work.runtime`) or for the host. `local` stays built in and is never an entry
  point. The published config schema still lists only the built-ins (tracked as bh-esnpc), so an
  external validator of that schema rejects a plugin name until the next contract major; `bh`
  itself accepts it.
- **`work.dispatch.loop` (`bh` | `gc`) and the `dispatch-owner:gc` label.** Declares who owns the
  dispatcher loop for a hive (the default `bh` changes nothing) or for one molecule (the label).
  A delegated owner stands `bh` down from picking ready work, the dispatcher lease, reclaim and
  the supervised service; `bh host dispatch status` and `bh doctor` report `delegated (loop: gc)`.
  Lifecycle verbs (claim, submit, review, merge, gate resolve) are unaffected. Verified against
  `src/beadhive/dispatch_loop_owner.py` (`declared_loop`, `OWNER_LABEL_GC`), `work_queue.py` and
  `localloop.py`.
- **`hq.path` (HOST-only) relocates the HQ checkout.** HQ resolves as `BH_HQ` (legacy `WS_HQ`),
  then `hq.path`, then `<BH_HOME>/hq`. HQ-adjacent state (HQ backups, fleet authority state,
  beadyard adoption journals) lives beside the resolved HQ directory only when `hq.path` is the
  source; with `BH_HQ` set or nothing set, state stays under `BH_HOME`, so an upgrade strands
  nothing. Verified against `hq_dir` and `hq_home` in `src/beadhive/config_paths.py`.
- **Restart adoption of adoptable runtime handles (`bh.runtime.handle`).** For a runtime that
  declares `adoptable = True` (sessions that outlive the loop), the loop records one
  `bh.runtime.handle` metadata document per bead when it schedules a turn and clears it on
  harvest or cancel. After a restart `bh work loop` adopts a live session instead of reclaiming
  its bead or scheduling a second session, unless the claim's `lease_expires_at` has passed
  (including inside `bd reclaim`'s grace window), in which case it is not adopted. The built-in
  `local` runtime is not adoptable and writes nothing. Verified against
  `src/beadhive/runtime_handle.py` and `localloop.py`.

### Behaviour change for runtimes

- **A raising `observe()` or `cancel()` is retried instead of crashing the pass.** The loop reads
  a raise as transient: it logs it, answers `running` and asks again next pass. After
  `runtime_error_limit` consecutive raises for one bead (default 3, `DEFAULT_RUNTIME_ERROR_LIMIT`
  in `localloop.py`) it answers `failed` with the error as the detail, so the bead gets a written
  cause rather than a heartbeated claim nobody can read. One clean answer resets the count. This
  applies to every runtime the loop drives, `LocalRuntime` included; before, a raise propagated
  and stopped the pass.

### Smaller fixes you may notice

- `bh work next` and the loop skip `dispatch-owner:gc` members; a triplet-less fleet entry renders
  an error row (or a clean error) in `bh host dispatch` verbs instead of a traceback.
- `bh host beads start` prints a status/stop/start recovery ladder when it is refused
  ([BEADS-SERVICE.md](BEADS-SERVICE.md)).
- `bh doctor` renders a delegated (`loop: gc`) dispatch state instead of reporting it healthy.
- An unheld, empty api hive lease is read as no lease instead of an error.
- Hub prune is suppressed when a fleet entry is malformed, and the skipped entries are reported.
- Runtime conformance kit: `beadhive.runtime.conformance` runs without pytest installed.

### Not in 0.41.0

The HQ-track items previously pencilled in for 0.41.0 are **not** in this release: the
`hq.sql_guard` default flip (an unset `hq.route: sql` host is still untouched and silent),
`bh hq release-catalog revoke` on an `api` host, fleet config publication on `api`, the
`--operator-key` flag for `release-catalog import`, and the deferred operator verbs listed under
"Deferred to a later release" in the 0.39.0 → 0.40.0 notes below. The separate host certificate
is tracked as bh-pm1s4.

## 0.39.0 → 0.40.0 — every host reaches HQ through hq-service (`hq.route: api`)

0.40.0 lets every frame and every CLI path reach HQ only through hq-service, behind the Gateway
`hq` plane, with no `hq.sql` block on the host. Hosts cut over one at a time. Nothing changes on
a host until you set `hq.route: api` there: a 0.40.0 host left on `hq.route: sql` behaves as
0.39.0 did (with one new `bh doctor` warning, below).

> **DO NOT START the cutover on any host until both of these are deployed on the HQ host:**
>
> 1. **hq-service `v0.1.0`** (commit `4e0fc6b`), and
> 2. **beadhive-gateway `v0.1.0`** (commit `2a400f8`, which closes `bh-gw-vm2i`).
>
> beadhive-gateway `main` at `7e22180` cannot carry this cutover: it has no `/plan` and
> `/apply` operator routes and no history-query routing, its bound-identity attestation is off,
> and it mints only the caller kinds `worker` and `operator`, while hq-service `v0.1.0` requires
> `host` for manifest writes and `frame` for admissions. The capabilities that Gateway
> must have are listed under "Required first". bh 0.40.0 itself is published independently of the
> Gateway: installing it changes nothing until a host sets `hq.route: api`.

This note is written to be followed literally, host by host. Values you must supply are in
`UPPER_CASE` (for example `HQ_GATEWAY_ADDRESS`). The Gateway binding shapes below follow
beadhive-gateway `v0.1.0`, `docs/operations/hq-plane.md` ("Principal kinds" and "Recipe").

### What changed

- **`hq.route` (HOST) selects the adapter.** `sql` (default) opens the HQ SQL server, `api`
  goes through hq-service. There is no fallback between them. The route resolves in this order:
  `BH_HQ_ROUTE`, then `hq.route`, then `hq.mode: api`, then `sql`.
- **`hq.mode` stays a FLEET key.** Hosts cut over one at a time with host-scoped `hq.route: api`
  (or `BH_HQ_ROUTE=api` for one command). Fleet `hq.mode: api` is the end state, once every
  host is on `api`. **Do not set fleet `hq.mode: api` in 0.40.0:** fleet config publication has
  no api route until a later release, and a config that resolves to `hq.mode: api` beside an explicit
  `hq.route: sql` is refused (`hq.mode api needs hq.route api (or no hq.route)`), which would
  also close the per-host rollback below.
- **Liveness on `api` (bh-65s71).** `beadhive-session-renew.timer` (launchd
  `dev.beadhive.session-renew`) is the only liveness writer, every 60 s, through hq-service.
  `heartbeat_sender beat` is a no-op and prints `beat skipped: hq.route api beats through
  session renew` (exit 0). Renew applies to an ACTIVE grant only: a CANDIDATE slot is refused
  (`no_current_grant`) and cannot promote by renewing, so a join must reach ACTIVE through open
  admission. `hq.session_via_port` and `hq.session_dual_write` are ignored on `api`.
- **Join on `api` (bh-obhfx).** `bh host init` publishes the manifest, `bh hq authority join`
  registers the incarnation (operator-bound) and open-admits the frame (frame-bound). No SQL
  login, grant or escrowed secret is created. Signed-mode fleets do not open-admit on `api`. In
  0.40.0 to 0.41.0 the registration step was refused with `HqPlaneUnavailable` naming
  `publish_registration`; from 0.42.0 it is published
  ([the 0.42.0 note](#hqroute-api-hosts-publish-their-signed-registration-bh-igd1m)).
- **Operator verbs on `api` (bh-lejfy).** `bh hq authority rebind`, `bh hq authority
  release-policy plan|apply`, `bh hq release-catalog verify` and `bh hq release-catalog import`
  go through hq-service. `import` signs with the key named by `BH_HQ_OPERATOR_KEY` (an
  environment variable in 0.40.0; the `--operator-key` flag for it is a later-release item).
- **The SQL plane guard (bh-d9anb).** Every HQ SQL opener off the hq-service host warns on an
  `api` host. Placement (`bh hq placement`), `bh hq migrate` and `bh hq authority prune-inbox`
  stay local to the hq-service host.
- **The `beadyard_id` pin (bh-jwymz).** On `api` each frame's host config must pin
  `hq.beadyard_id` equal to its committed manifest's `beadyard_id`. Without it a hive-lease claim
  fails with `beadyard_binding`. It is an explicit step below.
- **A frame's manifest comes from HOST keys (bh-6se58.3, wire 2.34.0).** On a host with
  `host.frame_id` set, `bh host init --role executor` publishes `frame_id`, `instance_ref`, the
  installed `release` and `capabilities` (from `host.instance_ref` or the new
  `bh host init --instance-ref` flag, and `host.frame.capabilities.*`; `arch` comes from the
  machine) in one `PUT /manifests`. It refuses, naming the key, when any input is missing, and on
  `hq.route: api` it also requires `hq.beadyard_id`. `--force` refreshes an existing manifest. A
  host with no `host.frame_id` is unchanged. The `--instance-ref` flag is new in wire 2.34.0.

### New and changed configuration keys

| Key | Scope | Env override | Meaning |
|---|---|---|---|
| `hq.route` | host | `BH_HQ_ROUTE` | `sql` (default) or `api`. |
| `hq.api.url` | host | none | Gateway `hq` plane base URL, e.g. `https://HQ_GATEWAY_ADDRESS:8443`. |
| `hq.api.unix_socket` | host | none | Absolute path of the Gateway `hq` plane proxy socket, instead of `url`. |
| `hq.api.client_cert`, `hq.api.client_key` | host | none | This host's mTLS identity (absolute PEM paths), set together. |
| `hq.api.ca_cert` | host | none | CA bundle that verifies the Gateway (absolute PEM path). |
| `hq.api.operator_public_key` | host | none | `ssh-ed25519 ...` operator key; authority, config and eligibility are verified against it. |
| `hq.api.floor_path` | host | none | Absolute path of this host's restore floor for api reads. **Required:** unset, every route=api authority read is refused and renew fails closed. |
| `hq.api.initial_revision` | host | none | Head the floor starts at when no floor file exists yet. |
| `hq.api.backend_identity` | host | none | Pinned HQ backend identity. |
| `hq.api.generation` | host | none | Pinned HQ authority generation (a string; see step C6). |
| `hq.beadyard_id` | host | none | Must equal the committed manifest's `beadyard_id` on `api`; `bh host init` on a `hq.route: api` frame refuses without it. |
| `host.instance_ref` | host | none | A frame's substrate instance identity; `bh host init --instance-ref` overrides it. Never inferred. |
| `host.frame.capabilities.isolation` | host | none | `kvm`, `microvm`, `container` or `workstation`. |
| `host.frame.capabilities.trust_zone` | host | none | `self-hosted` or `vendor-hosted`. |
| `host.frame.capabilities.harnesses` | host | none | List of harness names (set with `--json`). |
| `host.frame.capabilities.max_sessions` | host | none | Integer `>= 0`. |
| `hq.service_host` | host | `BH_HQ_SERVICE_HOST` | `true` on the hq-service host only. Default `false`. |
| `hq.sql_guard` | host | `BH_HQ_SQL_GUARD` | `warn`, `refuse` or `off`; unset by default. |
| `hq.mode` | fleet | none | Unchanged in 0.40.0 (see above). |

The five `hq.api` trust pins (`operator_public_key`, `floor_path`, `initial_revision`,
`backend_identity`, `generation`) are the same values hq-service is started with and the same
values a SQL frame already holds as `hq.sql.runtime_operator_public_key`,
`hq.sql.runtime_floor_path`, `hq.sql.runtime_initial_revision`,
`hq.sql.runtime_backend_identity` and `hq.sql.runtime_generation`.

### The SQL guard: what you will see

In 0.40.0 the guard acts only on a host that is `hq.route: api`, or that sets `hq.sql_guard`
explicitly. An unmarked `hq.route: sql` host stays silent. When something opens HQ SQL on such a
host it writes one stderr line per process, opener and call site, and changes no exit code or
output:

```text
warning: HQ SQL opener <Opener> is retired off the hq-service host (this host is hq.route: api; called from <module.function>). Reach HQ through hq-service (hq.route: api); a later bh release will refuse this. Silence: hq.sql_guard: off.
```

For placement, `bh hq migrate` and `prune-inbox` the text says `is hq-service-host-only` instead
of `is retired off the hq-service host`. `hq.sql_guard: refuse` raises `SqlPlaneRetired` before
connecting; `off` is silent. Setting `hq.route` back to `sql` silences it again (nothing else to
undo unless you set `hq.sql_guard`). You can preview the later default on a `sql` frame with
`hq.sql_guard: warn`.

`bh doctor` prints a new `# HQ route` section. The three shapes you will meet:

```text
# HQ route
  ⚠ WARN hq.route: sql
    hq.service_host: false
    hq.sql: present
    hq.sql_guard: unset
    hq.route is sql on a host not marked hq.service_host: the HQ SQL warning defaults on in a later release alongside refuse; cut this host over to hq.route: api
```

```text
# HQ route
  ⚠ WARN hq.route: api
    hq.service_host: false
    hq.sql: present
    hq.sql_guard: unset
    hq.route is api but a hq.sql block lingers: remove it (hq-service is the plane)
```

```text
# HQ route
  ✓ hq.route: api
    hq.service_host: false
    hq.sql: absent
    hq.sql_guard: unset
```

The last one is the post-cutover state of every host except the hq-service host. `bh doctor`
runs every section and can take a long time on a busy host; the quick equivalent is
`bh config get hq.route --scope host` (prints `api`) and `bh config get hq.sql --scope host`
(prints `✗ hq.sql is not set`, exit 1).

### Required first: hq-service and the Gateway

This release was proven against **hq-service `v0.1.0`, commit `4e0fc6b`**, in-process and against
its conformance corpora; no real staged run against a deployed hq-service is recorded (see
[the session cutover runbook](design/hq-service-session-cutover-runbook.md#2-required-before-the-cutover-a-real-staged-run-open-operator-step)).

1. **hq-service `v0.1.0` (`4e0fc6b`) is deployed and ready.** On the hq-service host, for the
   Compose deployment:

   ```sh
   docker image inspect --format '{{index .Config.Labels "org.opencontainers.image.version"}} {{index .Config.Labels "org.opencontainers.image.revision"}}' "$(docker compose -f STACK_DIR/compose.yaml images -q hq-service)"
   ```

   Expect `v0.1.0 4e0fc6b...`. For a systemd deployment, confirm the binary at
   `/usr/local/libexec/beadhive-hq-service` was built from that commit. Then read readiness on the
   service's own socket (the Gateway does not expose it):

   ```sh
   sudo curl -sS --unix-socket /run/beadhive/hq-service/hq.sock http://hq/readyz
   ```

   Expect HTTP 200 and no `cutover_incomplete`. If an older build (before bh-hq-pio.7) serves
   today, first follow hq-service `deploy/README.md`, sections "Schema migrations" and "Cutover"
   (`hq-service migrate`, `hq-service cutover -dry-run`, backup, `hq-service cutover`), and flip
   each frame within about 120 s of the restart, as
   [the session cutover runbook, section 4](design/hq-service-session-cutover-runbook.md#4-service-step-5-switch-the-frame-within-one-ttl-of-the-restart)
   explains.
2. **hq-service is started with `-operator-apply`** if the operator will run rebind,
   release-policy apply or catalog import on `api`. Without it every apply is refused
   `operator_apply_disabled`. Its database account holds the grants of `deploy/README.md`, Steps,
   item 2, including the **trusted-mode** grants (open admission and manifest publication commit
   unsigned; the join below needs them).
3. **beadhive-gateway `v0.1.0` (`2a400f8`) is deployed** (the gate at the top). Required Gateway capabilities:
   - the `hq` plane signing with its own `hq-` key under issuer `gateway/hq` (`bh-gw-jozq`), and
     hq-service's `HQ_GATEWAY_ISSUER` set to `gateway/hq`;
   - bound-identity attestation **on** (`principal_kind`, `frame_id`, `host_id` claims), minting
     the caller kinds hq-service `v0.1.0` checks (`api/writes.go`): `operator` for
     `POST /incarnations`, `host` for `PUT` and `DELETE /manifests/{host_id}`, `frame` for
     `POST /admissions/{frame}`;
   - history-query routing: query strings on `GET /history?since=`,
     `GET /eligibility/{frame}?release_id=&release_digest=` and `GET /hive-leases?prefix=`;
   - the operator `/plan` and `/apply` routes: `POST /authority/rebind/plan|apply`,
     `POST /authority/release-policy/{frame}/plan|apply`,
     `POST /release-catalog/{catalog}/import/plan|apply`;
   - every other route bh 0.40.0 calls: `GET /authority`, `/config`, `/eligibility/{frame}`,
     `/hive-leases`, `/release-catalog/{catalog}`; `POST /sessions/{principal}/{epoch}/renew` and
     `/evidence`; `PUT /heartbeats/{request_id}`; `POST /hive-leases/{prefix}`;
     `POST /incarnations`; `PUT` and `DELETE /manifests/{host_id}`; `POST /admissions/{frame}`
     (all under `/hq/lifecycle/v0`).
4. **bh 0.40.0 is in the release catalog and admitted by each frame's release policy.** A frame
   that installs a release its grant does not admit turns ineligible. Check before step C1 below,
   on the host that imports releases today (with its catalog settings file, still on `sql`):

   ```sh
   bh hq release-catalog verify 0.40.0
   ```

   Expect exit 0. If 0.40.0 is not imported yet, import it the way you do today. If a frame's
   release policy does not admit 0.40.0, widen it first with `bh hq authority release-policy
   plan|apply`, also the way you do today on `sql`.

### Order of the cutover

1. The hq-service host: mark it (section "The hq-service host").
2. `bead-frame-01`: install 0.40.0, cut over, verify, and let it hold through at least two
   conformance intervals (10 minutes) before the next host.
3. `bead-frame-02`: the same.
4. `xeno-mac` (the operator workstation): its operator credential is needed for the
   `bead-frame-03` join.
5. `bead-frame-03`: a fresh join through hq-service.
6. `beadhive-factory`.

### When rollback to `route=sql` stops being possible

- **Every step in this note is reversible** while all three hold: the host's config backup from
  step C2 still exists (it carries the `hq.sql` block); the frame's SQL login and its
  `frame_<p>_<e>_session` / `_evidence` tables still exist on the HQ server; and, if hq-service
  `v0.1.0` (or any build from bh-hq-pio.7 on) started serving during this cutover, you roll that
  service build back too. Once that build serves, it judges liveness only from its own rows, so
  switching a frame back to `sql` alone leaves it stale there within about 300 s
  ([runbook section 9](design/hq-service-session-cutover-runbook.md#9-rollback)).
- **The point of no return is outside this note:** dropping a frame's SQL login
  (`DROP USER '<principal>'@...`) or its session and evidence tables, hq-service
  `deploy/README.md` "Retiring the Python layout". **Do not do that in 0.40.0.** After it, that
  frame can never return to `route=sql`.
- **`bead-frame-03` never has a `route=sql` state.** Its rollback is withdrawal (its section).

### The hq-service host

Only if bh is installed on the hq-service host. Nothing else in this note runs there except the
certificate and binding steps (G1-G2).

```sh
bh config set hq.service_host true --scope host
```

- Keys: `hq.service_host` (host). Expect `✓ hq.service_host = True`.
- Check: `bh doctor` shows `✓ hq.route: sql` and `hq.service_host: true` under `# HQ route`.
- This host stays `hq.route: sql`. Placement, `bh hq migrate` and `bh hq authority prune-inbox`
  run here only.
- Rollback: `bh config unset hq.service_host --scope host`.

### Gateway procedures (run on the hq-service host, as root)

These are the hq-service `v0.1.0` `deploy/compose/bootstrap.sh` commands and the Gateway
`hq-authn.json` binding shape, one client at a time. Paths are the Compose deployment's; for a
systemd deployment the Gateway credentials are `/etc/beadhive/gateway/credentials/hq-*` and the
unit is `beadhive-gateway-hq`.

**G1. Issue a client certificate** (`N` names the client, e.g. `bead-frame-01`):

```sh
sudo -i
umask 077
N=bead-frame-01
cd /var/lib/beadhive/hq-plane-ca      # where bootstrap.sh put the hq plane CA (ca.crt, ca.key)
openssl req -quiet -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -subj "/CN=$N" -keyout "$N.key" -out "$N.csr"
printf 'extendedKeyUsage=clientAuth\n' > "$N.ext"
openssl x509 -req -in "$N.csr" -CA ca.crt -CAkey ca.key -CAcreateserial -days 365 -extfile "$N.ext" -out "$N.crt"
rm -f "$N.csr" "$N.ext"
openssl x509 -in "$N.crt" -outform DER | sha256sum | cut -d' ' -f1
```

- Keys: none. Expect the last line to print 64 hex digits: the certificate's identity for G2.
- Hand `$N.crt`, `$N.key` and `ca.crt` to the client (step C3). The key never goes anywhere else.
- Rollback: delete the three files; a certificate with no binding is refused (401).

**G2. Bind it in the Gateway.** Back up, edit a copy, validate, install, restart:

```sh
AUTHN=/etc/beadhive/gateway-hq/credentials/hq-authn.json
cp -p "$AUTHN" "/root/hq-authn.json.$(date +%Y%m%d%H%M%S)"
install -m 0600 "$AUTHN" /root/hq-authn.json.new
"${EDITOR:-vi}" /root/hq-authn.json.new          # add the binding to "bindings" (below)
python3 -m json.tool /root/hq-authn.json.new > /dev/null && echo valid
install -o root -g root -m 0400 /root/hq-authn.json.new "$AUTHN"
docker compose -f STACK_DIR/compose.yaml restart gateway-hq     # systemd: systemctl restart beadhive-gateway-hq
```

Gateway `v0.1.0` binds a certificate as exactly one `kind`: `worker`, `operator`, `host` or
`frame`. A `host` binding needs `host` and no `frame`; a `frame` binding needs both `frame` and
`host`. The scopes are `lifecycle:fleet` for manifests (`PUT` and `DELETE /manifests/{host_id}`,
`host` only), `lifecycle:admission` for admissions (`POST /admissions/{frame}`, `frame` only) and
`lifecycle:provision` for incarnations (`POST /incarnations`, `operator` only).

**One cert, one kind.** bh 0.40.0 has a single `hq.api.client_cert` and `hq.api.client_key`, and
the same `(provider, identity)` cannot be bound twice. A frame host therefore has one binding at
a time and swaps it: the `host` binding while it writes a manifest (`PUT` or `DELETE
/manifests/{host_id}`), the `frame` binding for admission, renew, eligibility and every other
call. Each swap is another run of G2 that replaces the entry for that certificate's identity.

An operator host no longer swaps for its operator calls (bh-vu6vpc): set `hq.api.operator_cert`
and `hq.api.operator_key` to the `operator`-kind certificate and bh presents it on the operator
routes only (`POST /incarnations` and the rebind, release-policy, manifest-publication and
release-catalog plan/apply), keeping `client_cert` for every other call. No synthesized
`BH_CONFIG` is needed.

A frame binding (`kind` frame):

```json
{"provider": "direct", "identity": "SHA256_FROM_G1", "principal": "FRAME_PRINCIPAL",
 "kind": "frame", "frame": "FRAME_ID", "host": "HOST_ID",
 "scopes": ["lifecycle:admission", "lifecycle:authority", "lifecycle:read",
            "lifecycle:session", "lifecycle:hive-lease", "lifecycle:heartbeat"]}
```

A host binding (`kind` host; its principal is a name you choose, matching
`^[a-z][a-z0-9_]{0,30}$`, for example `host_01`):

```json
{"provider": "direct", "identity": "SHA256_FROM_G1", "principal": "HOST_PRINCIPAL",
 "kind": "host", "host": "HOST_ID",
 "scopes": ["lifecycle:fleet", "lifecycle:read", "lifecycle:authority"]}
```

- `FRAME_PRINCIPAL` is the frame's hq-service registry principal (`frame_` plus 20 hex digits).
  The session routes refuse a call whose principal is not the caller's (`path_principal_mismatch`).
  Read it from the runtime database (`docker exec -it DOLT_CONTAINER dolt --host 127.0.0.1
  --port 3306 --no-tls --user root sql` on the Compose host):

  ```sql
  SELECT principal, frame_id, holder_identity, epoch FROM beadhive_hq_runtime.hq_principal_registry
  WHERE frame_id = 'FRAME_ID' ORDER BY epoch DESC;
  ```

  Use the row whose `holder_identity` is the frame's `HOST_ID` and whose epoch is highest.
- Expect `valid`, then the Gateway back up. Check from the client in step C5.
- Rollback: install the backup over `$AUTHN` (mode 0400) and restart the Gateway the same way.

### Cutover procedure for an existing host (C1-C10)

Run on the host being cut over, as the user that runs bh and its timers. Each step names the keys
it touches, what to expect, and whether rollback is still possible (it is, for every step, under
the conditions above).

C1-C10 writes no manifest: an existing frame's manifest is already published, `bh host init` and
`bh host rm` are the only steps that write one, and neither is in C1-C10. The frame therefore
holds only its `frame` binding (C4) throughout, and C1-C10 needs no binding swap. The swap
applies when you later write a manifest from this host (see "Known limitations").

**C1. Install 0.40.0, still on `route=sql`.**

```sh
uv tool install --force 'beadhive==0.40.0'      # keep your extras, e.g. 'beadhive[otel,github]==0.40.0'
BHPY="$(head -1 "$(command -v bh)" | sed 's/^#!//')"
"$BHPY" -c 'import beadhive.hq_frame_grant' && echo ok
```

- Keys: none. Expect `ok` (the module exists only from 0.40.0; do not trust `bh --version`).
- If the host runs the host daemon (`bh host daemon status`), restart it the way this host
  manages it (`bh host daemon stop`, then `bh host daemon start`). The timers pick up the new
  release on their next tick.
- Check: `bh host eligible` still reports the frame eligible. If `release_matches` fails, the
  grant does not admit 0.40.0: reinstall 0.39.0 (`uv tool install --force 'beadhive==0.39.0'`).
- `bh doctor` now shows the `⚠ WARN hq.route: sql` shape above. Expected.

**C2. Back up the host config.**

```sh
CFG="$(bh config path)"
cp -p "$CFG" "$CFG.pre-0.40.0"
HOST_ID="$(awk '/^host_id:/ {print $2}' ~/.beadhive/host.yaml | tr -d "'\"")"
echo "$HOST_ID"
```

- Keys: none. Expect a UUID. Keep `$CFG.pre-0.40.0` until the cutover has held: it is the
  rollback.

**C3. Install the client certificate from G1.**

```sh
install -d -m 0700 ~/.beadhive/hq-api
scp 'root@HQ_SERVICE_HOST:/var/lib/beadhive/hq-plane-ca/{N.crt,N.key,ca.crt}' ~/.beadhive/hq-api/
chmod 0600 ~/.beadhive/hq-api/*
```

- Replace `N` with this host's name from G1 (or copy the three files by any channel you trust).
- Keys: none.

**C4. Bind it** (G2 on the hq-service host, with this frame's `FRAME_ID`, `HOST_ID` and
principal). `bh config get host.frame_id --scope host` prints `FRAME_ID`.

**C5. Prove the binding before bh uses it.**

```sh
curl -sS --fail --cacert ~/.beadhive/hq-api/ca.crt --cert ~/.beadhive/hq-api/N.crt --key ~/.beadhive/hq-api/N.key https://HQ_GATEWAY_ADDRESS:8443/hq/lifecycle/v0/authority
```

- Keys: none. Expect `{"head": ..., "record": ..., "signature": ...}`. A 401 means the binding
  is missing; no TLS means the certificate is not from the plane's CA.

**C6. Write `hq.api` with the trust pins, and seed the api restore floor.** Read the pins this
host already holds:

```sh
bh config get hq.sql.runtime_backend_identity --scope host
bh config get hq.sql.runtime_generation --scope host
bh config get hq.sql.runtime_initial_revision --scope host
bh config get hq.sql.runtime_operator_public_key --scope host
bh config get hq.sql.runtime_floor_path --scope host
```

They must equal `HQ_BACKEND_IDENTITY`, `HQ_GENERATION`, `HQ_INITIAL_REVISION` in hq-service's env
file and its `operator.pub` (Compose: `/etc/beadhive/hq/`; systemd: `/etc/beadhive/hq-service/`).
Stop if they differ. Seed the api floor from the runtime floor, so the first verified read starts
at today's head (with no floor file it starts at `initial_revision` and must reach the current head
within 64 commits, `MAX_HISTORY` in `src/beadhive/hq_service_verifier.py`, or it is refused
`restore_floor`; derived from the code, not run against a real HQ):

```sh
install -m 0600 "$(bh config get hq.sql.runtime_floor_path --scope host)" ~/.beadhive/hq-api/floor.json
```

Then write the whole `hq.api` block in one command (`client_cert` and `client_key` must be set
together, and `generation` must stay a JSON string):

```sh
cat > ~/.beadhive/hq-api/hq-api.json <<'EOF'
{
  "url": "https://HQ_GATEWAY_ADDRESS:8443",
  "client_cert": "/ABSOLUTE/HOME/.beadhive/hq-api/N.crt",
  "client_key": "/ABSOLUTE/HOME/.beadhive/hq-api/N.key",
  "ca_cert": "/ABSOLUTE/HOME/.beadhive/hq-api/ca.crt",
  "operator_public_key": "ssh-ed25519 OPERATOR_PUBLIC_KEY",
  "floor_path": "/ABSOLUTE/HOME/.beadhive/hq-api/floor.json",
  "initial_revision": "INITIAL_REVISION",
  "backend_identity": "BACKEND_IDENTITY",
  "generation": "GENERATION"
}
EOF
"${EDITOR:-vi}" ~/.beadhive/hq-api/hq-api.json
bh config set hq.api --json --scope host "$(cat ~/.beadhive/hq-api/hq-api.json)"
```

- Keys: `hq.api.url`, `hq.api.client_cert`, `hq.api.client_key`, `hq.api.ca_cert`,
  `hq.api.operator_public_key`, `hq.api.floor_path`, `hq.api.initial_revision`,
  `hq.api.backend_identity`, `hq.api.generation` (all host).
- Expect `✓ hq.api = {...}`. Every path must be absolute (`hq.api ... must be an absolute path`
  otherwise). `hq.route` is still `sql`, so nothing uses these yet.
- Rollback: `bh config unset hq.api --scope host`.

**C7. Check the `beadyard_id` pin.**

```sh
bh config get hq.beadyard_id --scope host
bh host show "$HOST_ID" --json | python3 -c 'import json,sys; print(json.load(sys.stdin).get("beadyard_id"))'
```

- Keys: `hq.beadyard_id` (host). Expect the same UUID twice. If the first prints
  `✗ hq.beadyard_id is not set` and the second a UUID, pin it:
  `bh config set hq.beadyard_id MANIFEST_BEADYARD_ID --scope host` (expect
  `✓ hq.beadyard_id = '...'`). If both are unset (`not set` and `None`), leave it.

**C8. Trial the route for one command, then persist it.**

```sh
BH_HQ_ROUTE=api bh hq authority status
BH_HQ_ROUTE=api bh host eligible
bh config set hq.route api --scope host
```

- Keys: `hq.route` (host); `BH_HQ_ROUTE` only for the two trial commands.
- Expect from `status` a JSON object with `"authority_ready": true`, from `eligible` the frame
  eligible, then `✓ hq.route = 'api'`. Setting the route reads the fleet config through
  hq-service; if hq-service is unreachable it fails with `HqPlaneUnavailable` and writes nothing.
- **From here the frame's SQL session row stops moving:** renew now goes only to hq-service.
- If any unit sets `Environment=BH_HQ_ROUTE=...`, that value wins over the config for that unit.
- Rollback: `bh config set hq.route sql --scope host` (with `hq.sql` still present).

**C9. Renew once, then verify liveness.**

```sh
"$BHPY" -m beadhive.heartbeat_sender renew
"$BHPY" -m beadhive.heartbeat_sender conformance
systemctl --user is-enabled beadhive-session-renew.timer beadhive-heartbeat-conformance.timer
```

- Keys: none. Expect `{"renewed": ...}` (exit 0), conformance exit 0, and `enabled` twice. On
  macOS check `launchctl print gui/$(id -u)/dev.beadhive.session-renew` instead of `systemctl`.
- `beadhive-heartbeat.timer` is now a no-op; leave it or
  `systemctl --user disable --now beadhive-heartbeat.timer`.
- After at least 10 minutes, count refusals; expect `0` (on macOS, `0` for each file):

  ```sh
  journalctl --user -u beadhive-session-renew -u beadhive-heartbeat-conformance --since -15min | grep -c 'refused'
  grep -c refused ~/.beadhive/heartbeat/renew.err.log ~/.beadhive/heartbeat/conformance.err.log   # macOS
  ```

  One `seq_not_advanced` tick that heals on the next tick is expected
  ([runbook section 7](design/hq-service-session-cutover-runbook.md#7-expected-noise-seq_not_advanced)).
- Check the pin is honoured on the api path: `bh host eligible --json` does not report
  `"beadyard_binding": false`. For a hive this frame runs: `bh host eligible --hive PREFIX`.
- Rollback: `cp -p "$CFG.pre-0.40.0" "$CFG"`, then `"$BHPY" -m beadhive.heartbeat_sender renew`
  (the next tick writes the SQL session row again).

**C10. Remove `hq.sql`, once the cutover has held.**

```sh
bh config unset hq.sql --scope host
bh config get hq.sql --scope host
bh doctor
```

- Keys: `hq.sql` (host), removed.
- Expect `✓ unset hq.sql`, then `✗ hq.sql is not set` (exit 1), then under `# HQ route`
  `✓ hq.route: api` and `hq.sql: absent`.
- Optional proof that no SQL path remains: `bh config set hq.sql_guard refuse --scope host`,
  then re-run C8's `status` and `eligible` and C9's `renew`; each must succeed. Any HQ SQL opener
  now raises `SqlPlaneRetired` instead of connecting. Undo with
  `bh config unset hq.sql_guard --scope host`.
- Rollback: still possible. `cp -p "$CFG.pre-0.40.0" "$CFG"` restores `hq.sql` and the old
  route together (under the conditions in "When rollback to `route=sql` stops being possible").

### bead-frame-01 and bead-frame-02: in-place upgrade, then `route=api`

1. G1 on the hq-service host with `N=bead-frame-01`.
2. C1-C3 on `bead-frame-01`.
3. G2 with the frame binding for `bead-frame-01` (C4).
4. C5-C9 on `bead-frame-01`. Wait 10 minutes; C9's journal check prints `0`.
5. C10 on `bead-frame-01` when you are satisfied the cutover holds. Keep `$CFG.pre-0.40.0`.
6. Repeat 1-5 for `bead-frame-02` (`N=bead-frame-02`).

Rollback (either frame): `cp -p "$CFG.pre-0.40.0" "$CFG"`, then
`"$BHPY" -m beadhive.heartbeat_sender renew` and expect `{"renewed": ...}`; `bh doctor` shows the
`⚠ WARN hq.route: sql` shape again. To also return to 0.39.0:
`uv tool install --force 'beadhive==0.39.0'`. Optionally remove its Gateway binding (G2 rollback).

### xeno-mac: the operator workstation

The operator signs with the operator key `K` (an absolute path to the private key); the
workstation's Gateway binding is an operator binding.

1. G1 with `N=xeno-mac`. G2 with an operator binding:

   ```json
   {"provider": "direct", "identity": "SHA256_FROM_G1", "principal": "hq_operator",
    "kind": "operator",
    "scopes": ["lifecycle:operator", "lifecycle:provision", "lifecycle:read", "lifecycle:authority"]}
   ```

   `lifecycle:provision` is what lets this host register a joining frame's incarnation.
2. C1-C3, C5. C6: if this host has no `hq.sql.runtime_*` pins, take the four pins from
   hq-service's env file and `operator.pub`, and seed the floor from `bead-frame-01` after its
   cutover:

   ```sh
   scp bead-frame-01:.beadhive/hq-api/floor.json ~/.beadhive/hq-api/floor.json
   chmod 0600 ~/.beadhive/hq-api/floor.json
   ```

3. C8, without `bh host eligible` if `bh config get host.frame_id --scope host` prints
   `not set` (this host is not a frame; skip C7 and C9 then).
4. Verify the operator verbs (expected output from bh-lejfy):

   ```sh
   bh hq authority status
   bh hq release-catalog verify --all
   ```

   `status` prints JSON with `"authority_ready": true` and a `"revision"` (the current head).
   `verify --all` needs the `beadhive[release-verify]` extra and exits 1 if any row fails.
5. C10 when it holds. Keep the SQL operator settings file (`BH_HQ_OPERATOR_SETTINGS`): the verbs
   deferred to a later release still need it (below). **Leave `hq.sql_guard` unset on this host** for
   the same reason.

Operator commands on `api` (run here, `K` = absolute path to the operator private key):

```sh
bh hq authority rebind --frame FRAME_ID --confirm --operator-key K --expected-revision HEAD
bh hq authority release-policy plan --frame FRAME_ID --spec '^0.40'
bh hq authority release-policy apply --frame FRAME_ID --spec '^0.40' --plan-sha256 PLAN_SHA256 --confirm --operator-key K
BH_HQ_OPERATOR_KEY=K bh hq release-catalog import 0.40.0
```

- `rebind` prints `{"revision": "<new head>"}`; a stale `HEAD` exits 1 with `stale_revision`. In a
  trusted fleet the key is not used (`signature_needed` false). `--duration 7d` is optional;
  without it the authority does not expire.
- `rebind --frame` renames the frame's SQL principal (it hashes `config_revision`). It needs
  hq-service v0.1.8 or later (`bh-hq-c9s`), which carries the frame's registry route; bh refuses
  it against an older service. After it applies, re-point the frame's Gateway binding
  (`hq-authn.json`) to the printed `principal_after`. Preview with `rebind --plan --frame`. See
  [the frame's principal changes](HQ.md#authority-rebind) in docs/HQ.md.
- `release-policy plan` prints JSON with `plan_sha256`. On `api` that digest is api-only and
  differs from the SQL plan digest. Pass `--allow-downgrade` / `--allow-unknown-readers`
  identically on plan and apply.
- `release-catalog import` prints a result of `inserted` or `unchanged`; it is always signed.
  Add `--bundle F --wheel F --trusted-root F` for an offline import.
- `hq.release_catalog.auto_import`, if on here, still writes the catalog through the SQL
  settings file (it warns on `api`). `release-catalog revoke` and `provision` are refused on
  `api`: run them with `BH_HQ_ROUTE=sql` and the SQL settings file until a later release.

Rollback: `cp -p "$CFG.pre-0.40.0" "$CFG"`. Every operator verb then uses the SQL settings file
again.

### bead-frame-03: a fresh join through hq-service

No SQL login, grant or escrow is created at any step, and `hq.sql` is never set. The fleet must
be trusted (`hq.default_authority_mode: trusted`): a signed fleet has no api join.
`xeno-mac` must be on `api` with its operator binding first.

The join is: the frame writes its manifest (J7), the operator publishes it with the rebind and
registers the incarnation (J8), the frame admits itself (J10). On bh 0.40.0-0.40.2 the manifest
J7 publishes is never served (no step moved the authority onto it, `bh-hb75g`); use a bh with
`bh hq authority publish-manifest` on `xeno-mac` and hq-service v0.1.3 (J8's preconditions).

**A trusted fleet keeps an operator-signed authority** (hq-service v0.1.4, `bh-hq-gr9`; bh
`bh-j7pdz`). Whenever the operator passes `--operator-key`, bh offers the signature (`can_sign`)
and signs every operator publication (`publish-manifest`, `rebind`, `release-policy`), so the
authority stays operator-signed and a host in the default signed authority mode keeps reading
it, learning the trusted fleet from the signed snapshot. Over an operator-signed authority
hq-service v0.1.4 refuses every unsigned publication (`operator_signature_required`), the frame's
admission included: J10 is then a signed hand-off (J10a-J10c). With hq-service v0.1.3 bh still
signs whenever it holds the key (it re-plans without `can_sign`, which v0.1.3 does not know), but
v0.1.3 admits the frame unsigned and so unsigns the authority: run v0.1.4 when the authority is
signed.

Steps J4 and J9 bind the same certificate first as `kind` host (to publish the manifest) and then
as `kind` frame (to admit and renew). Gateway `v0.1.0` binds a certificate as exactly one kind, so
J9 replaces J4's entry; it does not add a second one.

**J1. Install 0.40.0 and the host identity.** C1 (without the `eligible` check), then:

```sh
grep -E '^(host_id|signing_key):' ~/.beadhive/host.yaml
```

Expect a `host_id` UUID and an absolute `signing_key` path with `SIGNING_KEY.pub` beside it.

**J2. Declare the frame in HOST config.** On `bead-frame-01`, read the pin:
`bh config get hq.beadyard_id --scope host`. On `bead-frame-03` (values are examples; use this
frame's):

```sh
bh config set host.frame_id bead-frame-03 --scope host
bh config set host.instance_ref INSTANCE_REF --scope host
bh config set host.frame.capabilities.isolation kvm --scope host
bh config set host.frame.capabilities.trust_zone self-hosted --scope host
bh config set host.frame.capabilities.harnesses --json '["claude"]' --scope host
bh config set host.frame.capabilities.max_sessions 2 --scope host
bh config set hq.beadyard_id BEADYARD_ID_FROM_FRAME_01 --scope host
```

- Keys (all host): `host.frame_id`, `host.instance_ref`, `host.frame.capabilities.isolation`
  (`kvm`, `microvm`, `container` or `workstation`), `.trust_zone` (`self-hosted` or
  `vendor-hosted`), `.harnesses` (a list), `.max_sessions` (integer `>= 0`), `hq.beadyard_id`.
- Expect one `✓ <key> = ...` line each (`harnesses` prints `['claude']`, `max_sessions` prints
  `2`). Check: `bh config get host.frame.capabilities --scope host` prints all four.
- `INSTANCE_REF` is the substrate's identity for this machine (for example its VM name); bh never
  infers it. You may pass it as `bh host init --instance-ref INSTANCE_REF` in J7 instead.
- `hq.beadyard_id` is required on `api`: `bh host init` refuses without it.

**J3. Certificate.** G1 with `N=bead-frame-03`, then C3 on `bead-frame-03`.

**J4. Host binding.** G2 with the `kind` host binding (G2's host JSON), `"host": "HOST_ID"` and
a host principal you choose, `host_bead_frame_03`. It stays the only binding for this certificate
through J8, so J7's `PUT /manifests/HOST_ID` is host-bound.

**J5. `hq.api`.** C5 and C6, with the four pins from hq-service's env file and `operator.pub`,
and the floor seeded from `bead-frame-01`:

```sh
scp bead-frame-01:.beadhive/hq-api/floor.json ~/.beadhive/hq-api/floor.json
chmod 0600 ~/.beadhive/hq-api/floor.json
```

**J6. Route, in HOST config.**

```sh
bh config set hq.route api --scope host
```

Expect `✓ hq.route = 'api'`. Set it in the HOST config, not only through `BH_HQ_ROUTE`: in
0.40.0 `bh host init` decides whether `hq.beadyard_id` is required from the raw `hq.route` key
(`bh-wyofx`), so a frame on `api` only through the environment is not refused early and fails
later at renew with a beadyard mismatch.

**J7. Write the manifest (frame, host-bound).**

```sh
bh host init --role executor
```

- One `PUT /manifests/HOST_ID`. In a trusted fleet it commits the manifest, but hq-service does
  not serve it yet: the served config is the one the authority pins. Expect `✓ published HOST_ID
  to HQ; pending a rebind`, naming the local copy it leaves for the operator
  (`<hq>/hosts/HOST_ID.yaml`) and `bh hq authority publish-manifest`. A missing input is refused
  before anything is written, naming the key (for example `set host.instance_ref in the HOST
  config or pass --instance-ref`, or `set host.frame.capabilities.trust_zone in the HOST
  config`); set it and re-run. To republish after changing a key: `bh host init --role executor
  --force`.
- `bh host show HOST_ID` prints "no host manifest in HQ" until J8 publishes it: expected here.

**J8. Publish with the rebind, then register the incarnation (operator, on xeno-mac).**

Preconditions (`bh-hb75g`):

- hq-service **v0.1.3 or later**, started with **`-operator-apply`**. An older service answers
  404 to the publication route; without the flag the apply is refused `operator_apply_disabled`
  (the plan still works).
- hq-service's config-database account holds the grants the publication needs (hq-service
  `deploy/README.md`, "Signed-fleet manifest publication"): `INSERT`, `UPDATE`, `DELETE` on
  `hq_config_meta`, `hq_config_documents` and `hq_config_publications`, and `EXECUTE` on
  `dolt_add`, `dolt_commit` and `dolt_branch` (the plan predicts the config commit on a scratch
  branch), plus the runtime operator grants (`UPDATE` on `hq_authority`, `EXECUTE` on `dolt_add`,
  `dolt_commit`). A signed fleet holds none of the config grants by default; a trusted
  deployment has the config ones except `dolt_branch`. Without them the plan fails as a storage
  error.
- The fleet config carries the `fleet.json` bh publishes beside `fleet.yaml`. hq-service before
  **v0.1.2** (the `bh-hq-3k8` fix, merge `f5dba49`, first tagged in v0.1.2) cannot read such a
  config and refuses `config_unreadable`; v0.1.3 includes the fix.

Copy the frame's manifest (`<hq>/hosts/HOST_ID.yaml`, the path J7 printed) to `xeno-mac` as
`~/HOST_ID.yaml` and the frame's public key (`SIGNING_KEY.pub` from J1) as
`~/bead-frame-03.pub`. Preview, then publish:

```sh
bh hq authority publish-manifest --manifest ~/HOST_ID.yaml --plan
bh hq authority publish-manifest --manifest ~/HOST_ID.yaml --confirm
```

- `--plan` writes nothing. Expect JSON with `"plan": true`, `"host_id"`, `"manifest_sha256"`,
  `"config_head"` and `"config_head_after"`. After J7's `PUT`, expect `"config_published":
  false`: the config already holds the manifest and only the rebind runs.
- `--confirm` publishes the manifest (if needed) and rebinds the authority onto the config head
  that holds it, in one operation. There is no separate `bh hq authority rebind` step. Expect
  `"outcome": "accepted"` and a new `"revision"`. Add `--operator-key ~/.ssh/OPERATOR_KEY` (to
  `--plan` too, so the plan shows `"signature_needed": true`): a signed fleet requires it, and in
  a trusted fleet it keeps the authority operator-signed (see above). Only a key-less trusted
  fleet, whose authority is unsigned and whose hosts are pinned `hq.authority_mode: trusted`, may
  leave it out. A refusal `operator_signature_required` says why and names the key: the
  authority is operator-signed, or the fleet is signed. After a key-less publication every host
  in signed mode refuses the unsigned authority, naming `hq.authority_mode: trusted`; a host
  pinned trusted learns the trusted fleet from it and joins without a hand-seeded state file
  (HQ.md, "Trusted fleets and `hq.route: api` hosts").
- If it reports `did not complete`, run the same command again: bh has already re-sent the
  apply, and a new plan sees the committed manifest and only rebinds. `stale_revision`,
  `plan_expired` or `plan_mismatch`: run it again.
- Check, from the frame: `bh host show HOST_ID --json` prints `frame_id`, `instance_ref`,
  `release`, `capabilities` and a `beadyard_id` equal to J2's pin.

Then register the incarnation:

```sh
bh hq authority join --frame HOST_ID --public-key ~/bead-frame-03.pub --confirm
```

Expect JSON with `"registered": true`, `"admitted": false`, and `"principal"` and `"epoch"`.
Note the principal. If it refuses with "hq-service does not serve it", the publication above has
not completed: re-run it.

To preview a plain rebind at any time: `bh hq authority rebind --plan` (writes nothing; shows
`config_moved` and the heads). A `rebind --frame` additionally needs every managed hive's
`frame_policy.config_revision` to agree, else `rebind_policy_ambiguous`; the publication above
rebinds no frame grant and has no such precondition.

**J9. Frame binding.** G2 again for `bead-frame-03`: replace J4's entry (same
`identity`) with the `kind` frame binding (G2's frame JSON) with `"principal": "PRINCIPAL_FROM_J8"`,
`"frame": "bead-frame-03"` and `"host": "HOST_ID"`. From here the certificate can no longer write
a manifest.

**J10. Admit (frame, frame-bound).**

```sh
bh hq authority join --confirm
```

Expect `"admitted": true` (`bh host provision --push` does the same). **The principal includes
the config head:** if the head moved between J8 and J10, this fails with
`incarnation_unprovisioned`. Then re-run J8's `join --frame`, update J9's binding with the new
principal, and re-run J10.

Over an operator-signed authority (hq-service v0.1.4, `bh-j7pdz`) J10 instead prints
`"admitted": false`, `"signature_needed": true` and `"admission_plan"`: hq-service refused the
unsigned admission and bh planned it. The frame holds no operator key, so the plan travels to the
operator as a file and back:

**J10a. Plan (frame).** The J10 command above. It writes the hand-off file
`~/.beadhive/state/hq-admission-HOST_ID.json` (`--record FILE` names another path) and prints
`"plan_expires_at"`: **J10b and J10c must complete within 15 minutes** of the plan's
`"issued_at"`. Running J10 again before the operator signs reports the same pending plan; after
the window it plans afresh. The file holds the plan, the frame's public key and, once signed,
the signature: nothing secret.

**J10b. Sign (operator, on xeno-mac).** Copy the file to `xeno-mac` as `~/admission.json`, then:

```sh
bh hq authority sign-admission --record ~/admission.json
bh hq authority sign-admission --record ~/admission.json --operator-key ~/.ssh/OPERATOR_KEY --confirm
```

- Without `--confirm` it reviews and writes nothing. Both check the plan against the current
  authority (read with the operator's binding) and refuse to sign unless it admits exactly this
  frame's host with this key at the current head, inside its window, and changes no other frame
  or authority field. Expect `"frame_id"`, `"host_id"`, `"key_fingerprint"` (compare with
  `ssh-keygen -lf ~/bead-frame-03.pub`), `"revision"` and `"next_revision"`; with `--confirm`,
  `"signed": true`.
- It calls no hq-service write route: the admission route is the frame's alone.
- "the authority moved since the frame planned" or "the plan's window has passed": re-run J10a.

**J10c. Apply (frame).** Copy the signed file back over
`~/.beadhive/state/hq-admission-HOST_ID.json`, then re-run `bh hq authority join --confirm`.
Expect `"admitted": true` and `"signed": true`; the file is removed. `stale_revision`,
`plan_expired` or `plan_mismatch` void the plan (the file is removed): re-run J10a.
`operator_signature_invalid`: J10b used a key other than the one hq-service verifies with
`-operator-key`. A refusal naming `hq.default_authority_mode: trusted` means hq-service is not
`-trusted` or the committed fleet default is signed: a signed fleet has no api join.

Why a hand-off and not the operator applying the admission (`bh-j7pdz`): Gateway v0.1.1 binds
`POST /admissions/{frame}` (plan and apply alike) to a `kind` frame principal of that frame
(`hqOwnFrame`), so an operator credential is refused there before hq-service sees it. Letting
the operator apply would mean widening the operator's binding to every frame's admission route.
The hand-off keeps each seat on its own routes (the frame on its own admission, the operator on
reads), keeps the operator key off the frame, and lets the operator see exactly what it signs.

**J11. Liveness.** The grant is ACTIVE as admitted, so it renews straight away:

```sh
"$BHPY" -m beadhive.heartbeat_sender units --install
systemctl --user daemon-reload
systemctl --user enable --now beadhive-session-renew.timer beadhive-heartbeat-conformance.timer
"$BHPY" -m beadhive.heartbeat_sender renew
"$BHPY" -m beadhive.heartbeat_sender conformance
```

Expect `{"renewed": ...}` and exit 0 twice; then C9's journal check and `bh host eligible`.

**J12. Verify.** `bh doctor` shows `✓ hq.route: api` and `hq.sql: absent` from the start.
Optionally set `hq.sql_guard: refuse` (C10) and repeat J11's `renew`.

Rollback for `bead-frame-03` is withdrawal, from the frame itself. `DELETE /manifests` is
host-bound and the certificate is now bound as `kind` frame, so first put the host binding back:
G2, replacing the frame entry for this identity with J4's `kind` host binding. Then:

```sh
bh host rm HOST_ID --force --confirm
```

Then remove its Gateway binding (G2). The admitted grant stays in authority: `frame-retire` has
no api route until a later release.

### beadhive-factory

The factory is cut over last, with C1-C10 like a frame, plus these checks first:

```sh
bh config get host.daemon.failover.enabled --scope host
bh config get hq.release_catalog.auto_import --scope host
```

- If failover prints `True`: the director's failover loop is placement, which is
  hq-service-host-only. Turn it off here before C8
  (`bh config set host.daemon.failover.enabled false --scope host`, then restart the host
  daemon), or keep the factory on `sql` in 0.40.0.
- If auto-import prints `True`: it keeps writing the catalog through its SQL settings file and
  warns on `api` (see xeno-mac).
- Operator verbs run from the factory with a frame (worker) binding are refused at the Gateway
  (403): run them from `xeno-mac`.

Rollback: as for `bead-frame-01`; re-enable the failover loop if you turned it off.

### Known limitations in 0.40.0

- **Catalog trust gap** (operator-accepted, bh-21vpt). hq-service `v0.1.0` catalog rows are
  unsigned. bh's interim restore-floor check accepts a same-sequence `hq_release_catalog`
  change when every row verifies by hq-service's own catalog verdict, so for catalog changes the
  service is a trust root, and a deleted row is invisible. Both close when `/history` reports
  row-level change kinds (`bh-hq-34d`).
- **Eligibility predicates on `api` are weaker than on SQL** for the conformance profile and
  `release_matches`.
- **The join principal includes the config head:** re-register (J8's `join --frame`) if the
  head moves before the frame admits.
- **A signed admission is a file hand-off** (J10a-J10c, `bh-j7pdz`): plan, operator signature
  and apply within the plan's 15-minute window; there is no HQ-carried hand-off yet.
- **`DELETE /manifests` is host-bound:** only the host itself can withdraw its manifest.
- **One certificate, one binding kind (bh-pm1s4).** bh 0.40.0 has a single `hq.api` client
  certificate and Gateway `v0.1.0` binds a certificate as exactly one kind. Every later manifest
  write from a frame host needs the swap: G2 puts the `kind` host binding back temporarily, then
  you run the write (`bh host init --role executor --force` after a release upgrade, or `bh host
  rm HOST_ID --force --confirm` for the rollback withdrawal), then G2 restores the `kind` frame
  binding. Until the restore the frame cannot renew or be admitted. A separate host certificate
  is tracked as bh-pm1s4 (not in 0.41.0).
- **`bh hq release-catalog revoke` and `provision` are refused on `api`;** they arrive in
  a later release.
- **`describe_incarnation` and `preflight` have no api route** (`HqUnavailable` naming the
  method).
- **`hq-parity` is unsupported** for the admission, operator and release-eligibility corpora
  ([HQ-PARITY-RUNS](HQ-PARITY-RUNS.md)).
- **Deferred to a later release (not 0.41.0):**
  - `cordon`, `drain`, `park`, `resume`, `quarantine`, `frame-retire`, `emergency`;
  - `observe`, `bind-beadyard`, `mode`, `release-upgrade`;
  - fleet config publication;
  - catalog revoke;
  - the guard's default flip to `refuse`.

## Shipped in 0.39.0 — upgrade every frame before the first `fleet.json` republish

- **Ordering requirement (bh-vrqne, bh-se4se).** Every publish and repair of the HQ SQL config now
  also commits `fleet.json`. A `bh` that predates it is inferred to reject that unknown document
  path and fail the whole snapshot read closed (inferred from the path pattern, not run). Upgrade
  every frame and host first, then republish; the republish is one-way until then. See
  [the migration runbook](design/dolt-hq-config-migration-runbook.md#fleetjson-projection-bh-vrqne).

## 0.37.1 → 0.38.0 — backfill for merge-heavy and forked repositories

- **New, opt-in: the git reader's fork boundary and tag filters (bh-19q4u, #159).** The `git`
  reader options `exclude_revs` (refs resolved on every run and excluded, so a fork reads only its
  own commits and follows upstream with no config edit), `tag_scope = range`, `tag_include` /
  `tag_exclude` (globs, exclude wins) and `since_date` (an explicit date; `since` is unchanged)
  are set under `backfill.sources.git.options` or per hive in
  `backfill.hives.<prefix>.sources.git.options`. Nothing changes unless you set them. A fork that
  rebases onto upstream changes its shas and so its unit keys. See
  [BACKFILL.md](BACKFILL.md).
- **Behaviour change: a branch-sync merge no longer makes a bead (#154, bh-8h2k8).** A merge whose
  subject is `Merge branch '<x>'` (optionally `into <y>`) or `Merge remote-tracking branch '<x>'`,
  and that names no pull request, used to become a unit like any merge; in one real repository 127
  of 169 merge units were such syncs, each proposed as a bead. Such a merge is now flagged
  `noise: branch-sync` and identify gives it a derived `SKIP` verdict, so a default run projects
  nothing for it. The unit stays listed by `bh backfill view unit`; the commits it brings in are
  released to the `commit` rule (so a `feat` commit becomes a commit unit as it would on a plain
  history); an operator `decide` and an existing `external_ref` still win; a pull request merge is
  never flagged. Beads an earlier run already made for a sync merge stay linked and are not
  removed. Opt out with `backfill.collate.noise = []`.
- **Behaviour change: merge units are titled from the pull request, not the merge subject (#154,
  bh-8h2k8).** Most merge subjects read `Merge pull request #N from org/branch`, which says
  nothing about the work. A merge unit is now titled by the first of: the merge body's first line,
  the subject of the oldest commit it brings in, a readable branch name, else the merge subject.
  Titles feed identify's lexical step, so verdicts of merge units can shift, and the git reader
  now records `body_head` on merge artifacts, so the first run re-reads the evidence once. Unit
  keys (the merge sha) do not change: a bead created earlier stays PRESENT through its
  `external_ref` and is never retitled. Opt out with `backfill.collate.merge_titles = subject`.
- **To get the 0.37.1 output back**, set both in the host config (or per hive under
  `backfill.hives.<prefix>.collate`): `noise = []` and `merge_titles = subject`.
- **New, opt-in: `backfill.collate.merge_types`.** Unset (the default) changes nothing. A list of
  merge types (conventional types, `untyped`, or `*`) limits the `merge` rule to merges of those
  types, derived from the branch prefix, then the merge's commits, and records each unit's `type`
  (see [BACKFILL.md](BACKFILL.md)).
- **New, opt-in: doc attachment for merge-heavy repositories (#157, bh-dviao).** Nothing changes
  unless you set them; each is also per hive under `backfill.hives.<prefix>.collate.attach`.
  `max_per_unit` caps what one unit takes from the `shared-path` and `lexical` tiers (`explicit`
  and `same-change` are exempt; the overflow goes to the next tier, then stands alone).
  `rename_guard` keeps a reorganising merge from collecting the docs it moved (the git reader then
  records a `renamed` attr, so the first run after turning it on re-reads the evidence). `own-add`,
  added to `tiers` after `same-change`, makes a unit of a doc a `docs:` commit added when no unit
  claimed that commit. `rank = proximity` picks the `shared-path` unit nearest in time to the doc's
  add commit and records the runner-up, shown by `bh backfill view unit`. `related` links are not
  part of 0.38.0. See [BACKFILL.md](BACKFILL.md).
- **New in reports: hidden commits (#154, bh-yg3ae).** A merge unit that ended residual (or NOISE,
  or an operator SKIP) used to swallow the commits it brought in: they were in no unit, child or
  link, so the plan silently lacked that work. The plan summary of `bh backfill history` now
  carries `hidden_commits` (`count`, `units`), `bh backfill view unit --json` a top-level
  `hidden_commits` with each unit's commit shas and a `hidden_commits` list on each affected unit
  row, and the text view prints them. The keys appear only when something is hidden; a run that
  hid nothing is byte-identical, and created beads do not change. Nothing to opt out of.
- **New, opt-in: `backfill.collate.identify.merge_fallback = commits` (#154, bh-yg3ae).** Replaces a
  merge unit that ends residual, NOISE or SKIP by the `commit`-rule units of its commits, in the
  same run. Default `none`. It gives up the one-bead-per-PR grouping for those merges, and never
  releases a merge an operator decided (`skip` or `noise`). To keep the old behaviour leave it
  unset.
- **New, opt-in: `backfill.collate.identify.merge_identity = commits` (#154, bh-yg3ae).** A merge
  none of whose commits has a baseline candidate is NEW instead of residual on a weak candidate its
  title matched; a merge whose commits partly match keeps the existing flow and the collation
  records which commits matched (`commit_candidates`). Default `unit`. Both options can be set per
  hive under `backfill.hives.<prefix>.collate.identify`.
- **New: `bh backfill decide --select` decides many units at once (bh-espkv, #162).** Repeat
  `--select <field><op><value>` (`=` or `~` regex, ANDed; fields `rule`, `kind`, `area`, `title`,
  `key`, `decision`, `status`, `type`, `noise`) instead of a unit key, for example
  `bh backfill decide --select noise=branch-sync skip`. It reads the run's `collation.json`
  (`--run-dir`), skips attach units and units that already have a live bead, supports
  `--dry-run`, and refuses more than `--max` matches (new `backfill.decisions.select_max`,
  default `200`, per hive under `backfill.hives.<prefix>.decisions`) without `--yes`. All
  decisions are written in one batch, each its own decision bead with the selector as its reason.
  The single-unit form is unchanged and nothing changes unless you pass `--select`. See
  [BACKFILL.md](BACKFILL.md#operator-decisions).
- **Collation files.** `bdlg.collation/1` gained members, written only when used (no version
  bump); a 0.37 collation still reads. A default 0.38 run over a repository with branch-sync
  merges writes the new vocabulary, which a `bh` older than 0.38.0 refuses, so do not read a 0.38
  run directory with an older `bh`. With both opt-outs above and no other new option the run
  writes the 0.37.1 collation byte for byte (as long as the attach options above stay unset). The
  identify options `merge_fallback` and `merge_identity` and the record member `commit_candidates`
  are written only when the opt-ins are on.

## 0.37.0 → 0.37.1 — backfill apply fixes

- **Fix: a create-mode `bh backfill history --until apply` no longer drops epic edges (bh-dvb8s,
  #163).** The apply wrote one bead per load in bead-id order, so a child whose id sorted before
  its epic lost its parent-child edge, and verification then failed with "unexpected corpus
  drift" and rolled back. The apply now writes a bead's edge targets first, and a loss the
  loader reports during a real write that the dry run did not announce fails the apply naming the
  bead and edge. Nothing to run; re-run a backfill that rolled back.
- **Fix: beads a create-mode backfill makes are no longer all P0 (bh-ohzms, #164).** `bd import`
  fills priority 0 when a record omits it, so every created bead (area epics and doc units
  included) ranked first for `ready` and `schedule`. Each create now states a priority from the
  new `backfill.collate.create_priority` (default `2`, `bd create`'s own default; `0`-`4`),
  overridable per hive under `backfill.hives.<prefix>.collate`. Beads created by earlier runs keep
  P0, since a matched bead is never rewritten. To find and re-prioritise the open ones, review the
  list first, then run the following (it also catches an `origin:backfill` bead you deliberately
  set to P0):

  ```sh
  bd list --label origin:backfill --priority 0 --status open,in_progress --limit 0 --json | jq -r '.[].id' | xargs -r bd update --priority 2
  ```

## 0.36.0 → 0.37.0 — backfill re-run control

There is no 0.36.1: the fixes planned for it ship here (see *Fixes* below).

- **Docs and planning readers take `exclude` (bh-pieo5, #155).** Set
  `backfill.sources.docs.options.exclude` / `backfill.sources.planning.options.exclude` to a csv of
  globs (trailing `/` = subtree, no `/` = file name at any depth) to keep templates, archives or
  generated docs out of a backfill; an explicit file an exclude matches is dropped with a warning.
  Unset by default, so existing runs are unchanged.
- **Default change: a backfilled doc bead is no longer closed by its add commit unless the doc
  says it is done (bh-f4t6r, #153).** `backfill.collate.status.doc_default` is new and defaults
  to `from-doc`. A doc-only unit (no merged or committed change, release, closed tracker item or
  plan done marker behind it) whose doc declares `draft`, `proposed` (`status.doc_open`) or a
  "design only" status is now created **open**, with its add commit as the creation moment and no
  close event; other doc units still close, at the add commit or else the declared date. *Why:*
  backfill writes a timeline, not a snapshot, so a draft doc's add commit must not be recorded
  as a close that never happened. *Effect:* those beads now appear in `bd ready`; filter them with
  `bd ready --exclude-label origin:backfill`. *Opt out:* set
  `backfill.collate.status.doc_default = "closed"` for 0.36 output (identical for git-history
  runs; a docs-only unit with a declared date now closes at that date in every mode but
  `open`). **Existing beads are untouched**: only beads created by a run after the upgrade
  follow the setting, and a created bead is never rewritten. A collation recorded by 0.36
  reads back as `closed`.
- **A docs-only `create = propose` run no longer creates beads from nothing (bh-uysl1).** A unit
  with no evidence moment at all (no add commit, no declared date) is skipped and reported as
  `skipped: no evidence moment` in the plan summary and `bh backfill view unit`, whatever
  `doc_default` is. The default `git,docs,planning` run changes only as above.
- **Per-hive backfill config (bh-g71fi, #156).** `backfill.hives.<prefix>.*` in the host config
  overlays the `backfill` block for one hive (`BackfillConfig` minus `judge`; mappings merge, lists
  and scalars replace), so `collate.areas`, `collate.create` and the readers' options can differ
  per hive. `bh config get <key> --hive <prefix>` prints the effective value and its layer. Off by
  default: a hive with no overlay behaves as before. See
  [CONFIGURATION.md](CONFIGURATION.md#backfill-hives).
- **`bh backfill decide` records per-unit decisions (bh-2sicb, #155).** `decide <unit-key>
  skip|noise|link [<bead>]` (and `decide --deleted <bead-id> skip` for a bead already deleted)
  writes one closed `decision` bead per unit into the hive's bead store; re-runs honour it, and
  `backfill.decisions.on_delete = ignore|report|skip` (default `ignore`) can detect deleted beads.
  A collation holding a decision uses the new `decision` step and `SKIP` class, which a pre-0.37.0
  reader rejects; without decisions nothing changes.
- **A re-run now appends the later transitions of a bead it created (bh-1vkff.3).** With
  `from-doc` creating open beads, a re-run moves an open `origin:backfill` bead to `in_progress`
  when its unit has an opened review, and closes it when closing evidence appears (a merged
  review or change, a release, a closed tracker item, a plan done marker), each at the evidence's
  own time and never rewriting an earlier event. A closed bead, a hand-made bead and a bead a
  person moved are never touched. New `backfill.collate.status.close_on_evidence` and
  `in_progress_on_evidence` (both default `true`; `false` keeps the current phase). Newly
  created beads whose unit has an opened review start `in_progress` instead of `open`. A doc
  bead now also matches the change its doc later attaches to, instead of a duplicate bead. See
  [BACKFILL.md](BACKFILL.md#timeline).

### Fixes (no action required)

- **Python 3.11 loads again (bh-oyueb).** 0.33.0 through 0.36.0 crashed at command load on
  Python 3.11 (`ValueError: mutable default <class 'mappingproxy'>`) because nine frozen-dataclass
  fields used a shared `MappingProxyType` default; they now use `default_factory`. 3.12+ was
  unaffected.
- **A rolled-back backfill apply no longer hides what it created (bh-12hka).** Rolling back a
  failed create-mode `bh backfill history` apply still retires the created beads (closed, reason
  `backfill-rollback`; never deleted), but the audit now names them (`rollback_retired`,
  `rollback_retired_count`), a created bead that is still open or missing after rollback is
  reported as `rollback_residual` (state `rollback_failed`) instead of being skipped, and a
  re-run revives a retired bead in place rather than matching it as already present.
- **Roadmap is read once on case-insensitive filesystems (bh-29lke).** With no planning files or
  globs configured, `ROADMAP.md` and `roadmap.md` resolved to the same file on macOS and every
  item appeared twice; discovery now collapses names that are the same file. Explicit `files` and
  `globs` are unchanged.
- **Re-run behaviour documented (bh-muu6r).** `docs/BACKFILL.md` gains "Re-running after hand edits":
  a re-run matches by `external_ref`, never rewrites an edited, closed or reopened backfilled bead
  and proposes a deleted one again as NEW, so close unwanted beads rather than deleting them.

## 0.35.10 → 0.35.11 — patch fixes

No action required. The new `bh doctor` findings are read-only: the two outbox ones are silent
while intake, the outbox or the tracker plugin is off, and the stray-delivery one reads only the
bead store.

- **Epic landing never plain-closes a bound report (bh-p28yo).** A report bound to an external
  issue is tracked, not adopted, by the planner; if one still carries a child-of edge,
  `bh work finish` leaves it open and warns instead of closing it past the intake close path.
- **Closed report, open issue (bh-cd03d).** `bh doctor` gains section `intake_reports` (also the
  `intake_reports` key of `bh doctor --json` and the `beadhive://doctor` resource). Its
  `closed_open_issue` rows list a closed bound report whose issue the run's single issue listing
  shows open, and name the repair: `bh work outbox backfill-close`, `bh work outbox draft` for the
  shapes backfill does not cover, or `outbox send` when a close is already drafted. No listing is
  made when no closed report is bound to the tracker project; a failed listing is one
  `issue_listing_failed` row.
- **Abandoned completion notice (bh-c0x0i).** `notification_behind` rows list a closed report
  whose completion comment was abandoned (delivery, notified and the abandoned record id). A
  report whose issue a sent close closed counts as told and is not listed, so reports you replied
  to by hand and closed with `backfill-close` stay quiet. Repair: draft the reply with
  `bh work outbox draft` plus `backfill-close`, or leave it when the silence was deliberate.
- **Stray delivery on a rejected report (bh-qwv0t).** `stray_delivery` rows list a rejected report
  that still carries `delivery:`, and the new `bh work delivery sweep [--repair]` clears it. It is a
  dry run unless `--repair` is passed, writes only the bead store and never contacts the tracker;
  follow it with `bh work labels sync --include-closed` to draft the label removal on the issue.
  The wire catalog gains the `work delivery sweep` operation.

## 0.35.9 → 0.35.10 — tracked GitHub reports reply, close and relabel their issue (bh-r5dxi)

No action required.

- **Labels sync covers closed reports with open issues (bh-vojht).** `bh work labels sync` (without
  `--include-closed`) now also drafts for a closed bound report whose issue the run's single issue
  listing shows open, so a report closed at completion no longer leaves its live GitHub issue with
  stale `bh:delivery/pending` / `bh:progress/started` labels. A closed report whose issue is also
  closed still needs `--include-closed`. Still one issue listing per run; drafts only.

- **`triage apply` drafts the reply of a tracked or new proposal (bh-ac6tz).** A `tracked`,
  `partially-fixed` or `new` proposal that carries `reporter_text` now plans a `draft reply` step
  after its accept, on a bound report with an outbox, instead of silently dropping the verified text
  (GitHub #96). The reply is drafted only, held for review, and carries no close: the work is not
  done, so the issue stays open. `--dry-run` lists the step; a re-run drafts nothing new; a proposal
  without `reporter_text` plans no reply.

- **Completion drafts the reply and the issue close (bh-cir2q).** A report tracked onto work used
  to close locally when the work merged (or was released) with nothing drafted unless
  `intake.external.milestones.draft_on_<event>` was on, so its GitHub issue stayed open and the
  reporter heard nothing. With the outbox on, the milestone that completes a bound report (merged
  under `close-on-merge`, released under `close-on-release`) now ALWAYS drafts its record,
  whatever `draft_on_merge` / `draft_on_release` say, and that record carries an `issue.close`
  (reason completed) on its comment while the tracker enables `issue.close`
  (`plugins.<id>.write.issue_close.enabled`; without it the record is comment-only). The report
  closes locally only once that record's comment is sent, abandoned or superseded by a settled
  record; approve and send it through the outbox as usual. `draft_on_merge` / `draft_on_release`
  now only choose whether a NON-completion milestone drafts a progress notice (a `merged` notice
  under `close-on-release`, a `released` notice under `close-on-merge`);
  `append_release_to_closed` still only lets that `released` notice be drafted, comment only, for
  a report already closed. Unbound reports and hives with the outbox off close at once, as before.
  A re-run of `bh work merge` / `bh work delivery release` drafts nothing new, except that an open
  report that already completed with no completion record gets it. Under `close-on-merge`, a
  `released` record drafted while the `merged` record's close is unsent supersedes it and inherits
  its close; the report stays open until the `released` record is sent or abandoned. With
  `issue.close` disabled on the tracker (`close_enabled` off) the completion record is
  comment-only and the report closes locally once it is sent, leaving the issue open by operator
  choice.

- **`outbox backfill-close` recovers tracked reports closed with their issue open (bh-iyog8).**
  Reports completed before this release (the 0.35.9 reports among them) were closed locally at
  `delivery:merged` / `delivery:released` with nothing public drafted, or with a comment-only
  reply, so their GitHub issues are still open. `bh work outbox backfill-close [--dry-run]` now
  also considers a closed bound report with that delivery whose issue the run's one listing shows
  open: it attaches an `issue.close` (reason completed) to the latest reply or milestone record
  that has a live comment and no close, even if that comment was already sent (the close then
  approves and sends on its own), and otherwise drafts the completion record (the `released` or
  `merged` wording) with the close. Delivery `pending`, an unlinked report and an issue that is
  closed already are skipped with a reason; a re-run drafts nothing twice. Drafts only: approve
  each close with `outbox approve --op close:<digest>` and send it as usual. Needs the outbox and
  `plugins.<id>.write.issue_close.enabled`, as before.

## 0.35.8 → 0.35.9 — escalate, submit history budget, landing, verdict self-heal (bh-69snf)

No action required.

- **Long `bh escalate` messages (bh-3egoy).** `bh escalate '<message>'` now accepts a message of any
  length: the bead title is the message's first line (cut at a sentence or word boundary, at most
  120 characters) and the full message is the bead description, so a long or multi-paragraph report
  is no longer rejected by bd's 500-character title limit and no longer truncated in `bh hq intake`
  / `bh work list`. A failed `bd create` is reported with bd's own error message instead of a bare
  `{`.

- **Submit history budget (bh-69snf).** `bh work submit`, `submit --group` and the merge-time
  re-check now count only a branch's first-parent commits over its base against `max_commits`, and
  check conventional subjects on those commits (the refresh merge commit included). Commits that a
  refresh merge of the integration branch brought in are already reviewed upstream and no longer
  count, so a child that merged a refresh is no longer refused with "N commits over base". A branch
  with more own commits than `max_commits`, or a non-conventional own subject, is still refused.
  Epic submit is unchanged. Fixes GitHub #88, #27 and #26.

- **`review_gate: gh:pr` submit opens the PR and the gate waits on it (bh-srb1r).** Before,
  `bh work submit` pushed the branch and opened a `gh:pr` gate with no PR number, so `bd gate check`
  reported `no PR number specified` forever and `bh work land` refused the bead as not
  `pr-pending`. Now submit opens the PR for the pushed branch against the bead's integration base,
  or adopts the PR already open for it (a resubmit never opens a second one); opens the review gate
  with that PR number (`--await-id`), so `bd gate check` resolves it when the PR merges; and records
  `landing=pr-pending`, so `bh work land <id>` closes the bead once GitHub reports the PR MERGED (it
  also resolves the review gate if `bd gate check` has not yet). `gh` must be on PATH and the hive
  GitHub-backed; otherwise, or when `gh pr create` fails, submit refuses before opening any gate.
  Agents that opened the PR themselves after submit no longer need to: submit adopts an open PR. A
  bead stuck by the old behaviour unsticks with a plain resubmit, which replaces the PR-less gate.
  Contribution (`kind: external`) hives are unchanged. The `pr-merge` gate that `merge`/`finish`
  open under `work.landing: pr` now carries the PR number too. Fixes GitHub #35 and #50.

- **A lost verdict pointer heals from its green run (bh-0qazu).** A crash, OOM kill or `SIGKILL`
  after a validation run's manifest completed green but before its verdict pointer was written no
  longer throws the green away: the next verdict read for the same tree and command rebuilds the
  pointer from that manifest (when the pointer is missing or still names the previous green) and
  reuses it instead of re-running the gate. Only a retained completed, qualifying-green, fresh
  manifest for exactly that tree and command hash can do this; red, none, running, stale and
  different-identity runs still miss, and `bh release await` still tells a red gate from a missing
  one. One new verb, part of the fix and published in wire 2.26.0: `bh work validation reindex
  [--rev REV | --tree TREE] [--dry-run] [--json]` rebuilds pointers from the retained run manifests
  and lists each identity as `rebuilt`, `unchanged`, `refused` or `revoked`, with the reason; it is
  idempotent and `--dry-run` writes nothing. Optionally run it once after upgrading (`--dry-run`
  first) if a crash left greens without pointers; prefer it over `--override-validation`, which
  records a bypass rather than the green that ran. See [WORKTREES.md](WORKTREES.md). Fixes GitHub
  #89 and #110.

### Landing closes a bead whatever its assignee (bh-ikygx)

`bh work land` closed a bead directly with no actor, so bd's assignee-vs-actor guard refused it
whenever the landing seat was not the developer seat that did the work (reports #87, #44, #132).
`land` now closes through the same assignee-aware path as `merge` and `finish`; the assignee guard
stays on `claim` and `resume`. `bh worktree mark-landed` records the resolved acting identity
(`$BH_DEV`, `work.identity`, then git; the published wire catalog cannot take a new `--as` parameter
within this major) on the close, and lets a dispatcher/merger seat or the operator close another
seat's bead; a `dev/<name>` seat may only close its own. A close that still fails now names `bh
worktree mark-landed <id>` instead of telling you to close it manually or force it.

## 0.35.7 → 0.35.8 — outbox speed (bh-womf3)

One new HOST-only key, `hq.authority_expiry_recheck_s` (default `300`, `0` re-reads on every
command), sets how often a command re-reads the authority status for the expiry warning. Two new
outbox keys pace every outbox write (on by default, below), and two new host-level files hold the
pace's ledger; no record or document changes shape. The changes below make an outbox batch, or a
single send, cheaper or measurable, and one paces and stops it.

### Every outbox write is paced: 80 a minute, 500 an hour, and a stop on the first rate limit (bh-eqtxv)

**Behaviour change on upgrade, with no config change.** `bh work outbox send` and `send-approved`
pace every GitHub **write request** they make (not every operation: a `labels.change` is one `POST`
plus one `DELETE` per removed label, and a rate-limit resend counts again), counted across every
command and every hive on the host. Design:
[`intake-outbox-paced-send-design.md`](design/intake-outbox-paced-send-design.md).

- **Every outbox write request is paced at 80 a minute** (GitHub's documented limit of 80
  content-generating requests a minute), counted in a host-level ledger that records each
  request as it starts, so at most 80 start in any 60 s on the host (the exact bounds and
  their exceptions are below). A 270-operation batch
  that would take about 164 s after this release's other changes takes about 210 s (about 3.5
  minutes); today's batch, before them, starts far fewer than 80 a minute and is not slowed in
  practice. Sends stay serial.
- **A batch stops before an operation whose requests do not fit in 500 an hour**, with
  `stopped: hourly_budget`; the outcome says when enough of the hour frees
  (`pacing.budget_frees_at`, and the time in `stopped_detail`). It never waits the hour out.
- **A batch stops on the first rate limit** GitHub answers (`stopped: rate_limited`), including a
  `retry-after: 0`; the request that saw it finishes its own retries. Before, the operation was
  reported and the batch went on.
- **A batch stops on the first `SIGINT`** after the operation in flight finishes and writes its
  outcome (`stopped: interrupted`; a second `SIGINT` aborts as before), and **on an unexpected
  error in one operation** (`stopped: error`, the command exits non-zero; that operation may be
  left `sending`, which the next run recovers and `bh work outbox reconcile` settles). Before,
  both aborted the whole batch.
- **JSON contract change:** `stopped` is now a **reason code** (`not_primary`, `rate_limited`,
  `hourly_budget`, `interrupted`, `error`) and its text moves to a new `stopped_detail`. Before,
  `stopped` was the `not_primary` detail text. Scripts that test `stopped` for truthiness keep
  working; scripts that parse its text do not. The batch JSON also gains
  `"pacing": {"writes_per_minute", "writes_per_hour", "requests", "waited_seconds",
  "budget_frees_at"}`, and the `timings` block a `pacer_wait` phase.
- **Operations not started are now listed in `failed`** with the stop reason (before, a
  `not_primary` stop left later reports out of the outcome). Every one stays `approved` with its
  grant, so **re-running `send-approved` continues where the batch stopped**, with no new approval.
- A single `bh work outbox send` can be refused with a new refusal reason, **`hourly_budget`**,
  when its request does not fit in the hour.
- **Two new host-level files**, created on first use: the write ledger
  `$XDG_STATE_HOME/beadhive/github-writes/<api host>.ledger` (falling back to
  `~/.local/state/beadhive/github-writes/`; `<api host>` is `api.github.com`, or the GHES host of
  `plugins.tracker-github.base_url`) and its lock `<api host>.ledger.lock`. Deleting the ledger
  forgets the last hour; both are safe to delete while no send runs. An unreadable ledger is
  reported once and counted as a full minute; a ledger that cannot be written stops the batch
  with `stopped: error` before any further write-ahead (a single `send` fails `store_error`).

**The bounds, exactly** (derived from the code and each pinned by a test):

- **Minute: at most 80 request starts in any 60 s on the host, strictly**, across every command
  and hive: each request start is one locked ledger step that waits while the last 60 s hold 80.
  Two exceptions: a **forward step of the wall clock** makes the ledger's entries look older, so
  in the minute after the step **at most 80 extra (100% over) may start, once per step** (a step
  back only delays); and a ledger that **stops being writable mid-operation** lets that one
  operation's remaining requests go unrecorded (at most its own requests, below), then the batch
  stops with `error`.
- **Hour: at most 500 request starts in any rolling hour**, except that a request inside an
  operation is never refused. **One command alone** goes over by at most its in-flight
  operation's **unexpected** requests (its expected ones are checked before the write-ahead):
  3 rate-limit resends per request plus, for `issue.fields`, one retry on stale field ids with
  its own 3 resends, so **at most 7 extra (1.4% over) for `issue.fields`, 3 × (1 + removals) for
  `labels.change`, 3 (0.6%) for every other kind**. **k commands racing** on the shared ledger
  can each also start their own in-flight operation's requests past the same last free slot, so
  **at most the sum of their in-flight operations' requests plus those extras** (two other
  one-request operations: 2 extra, 0.4%). Every request over the hour is recorded and stops its
  command with `hourly_budget`.

**The keys** (`intake.external.outbox`, per hive; each command applies its own hive's values to the
shared host count):

| Key | Default | Allowed |
|---|---:|---|
| `send_writes_per_minute` | `80` | `1` to `80` |
| `send_writes_per_hour` | `500` | `1` to `500` |

These are safety limits, not tuning knobs: a value above GitHub's documented figures is **refused
at validation** (never clamped), and there is **no unpaced mode** (no `0`). Lower values stay
configurable (an account shared with heavy web-interface use, a sandbox). The cap covers this
host's outbox writes only, not other hosts, bh's label-definition writes, `gh` or the web
interface on the same account; the stop on the first rate limit is the backstop for those.

**Rotation.** The defaults apply as soon as a host runs 0.35.8, with nothing written. Only a hive
that wants **lower** values sets the keys, and because config sections forbid unknown keys it does
so only after every host that loads the hive's config runs 0.35.8 (a fleet config write: it needs
the operator's binding). **Rollback:** lowering the keys is the only knob; downgrading a host below
0.35.8 restores unpaced sends there (remove the keys first if they were set). No wire change: the
operation catalog is unchanged, so the wire stays at 2.25.0; the intake outbox document keeps
schema 1.

### One GitHub client and one field-definitions read per command

- **One HTTP client per command** (bh-vy7dx). A command (`bh work outbox send-approved`,
  `bh work labels approve --batch`, the other intake verbs) builds one GitHub client and
  connection pool for the whole command instead of one per operation, which cost about 34 s over
  a 270-operation batch. The credential is unchanged: the token is still resolved once per
  operation and sent on each request, so with `credential.per_invocation_cache` off a token
  rotated or revoked mid-command is still picked up by the next operation. The host daemon's
  discovery timer keeps its adapters for its whole life and still builds a client per
  operation.
- **The org's issue-field definitions are read once per command** (bh-n0h15). An `issue.fields`
  write used to `GET /orgs/{org}/issue-fields` first every time (135 extra requests, about 47 s,
  in a 270-operation batch). The answer is now remembered for the command. It is checked, not
  trusted: a field or option missing from it, or a `404`/`422` from the write, drops it, reads
  the definitions once more and retries once (on the same single-use grant, since a `4xx` wrote
  nothing); a second failure is the normal error. The daemon remembers nothing across
  operations.

### Every batch measures itself (`timings` in `--json`, bh-17g6b)

`bh work labels sync`, `bh work labels approve --batch`, `bh work outbox send-approved` and
`bh work outbox send` add a measured `timings` object to their `--json` output: process start to
first work, the config load, the intake lock and host check, the store's reads and writes and
GitHub's requests (each as a count and a total in milliseconds), in total and per hold of the
intake lock. It is additive output only: no config key, no state change, and the outbox record and
receipt shapes are unchanged, so the wire stays at 2.25.0. The shape is documented in
[CONFIGURATION.md](CONFIGURATION.md#where-a-batch-spends-its-time-the-timings-block-bh-17g6b). The
`-m perf` model now reads a recorded profile (`tests/fixtures/intake_batch_profile.json`) instead of
constants in the test.

### The outbox, thread and labels verbs start faster (bh-lwz8a)

`bh work outbox <verb>`, `bh work thread <verb>` and `bh work labels <verb>` no longer import the
whole command tree: the entry point composes just those groups from the operation catalog, with the
same root callback (config and identity memos, migrations, warnings, telemetry, setup gate) and the
same handlers, so flags, output, exit codes and `--help` are unchanged. On the factory this cut the
per-process floor of one of these commands (wall clock less the verb) from about 4.9 s to about
3.3 s; `timings.startup` in `--json` shows it per run. Logging is configured as before (`log.level`
/ `log.format` for every record). Shell completion, `bh --help`, `bh work --help`, a group's own
`--help` (`bh work outbox --help`) and every other verb still go through the full tree. Commands run
outside a managed worktree also skip importing the worktree module for the telemetry overlay.
Nothing to do on upgrade. The single-send target of 3 s is not met yet: the process floor alone is
still about 3.3 s, before the host check and GitHub's requests (a single send models at about 6.8 s,
was 7.9 s); bh-wmmfo follows it up.

## 0.35.6 → 0.35.7 — typer 0.29 supported, the typer cap lifted

`bh hq authority --duration` and `bh hq placement --tenure` no longer use the typer internals that
typer 0.29 removed; they parse `7d` / `36h` / plain seconds through typer's public
`Option(parser=...)`, so the value on the wire is still whole seconds, `--help` still shows
`INTEGER`, and a bad value is still a usage error. 0.35.7 therefore allows `typer>=0.12,<0.30`,
and a fresh install resolves typer 0.29. Nothing else changes: no new keys and no state change.
From typer 0.28 on, typer itself prints other option types as `<int>`, `<str>` and `<bool>` in
`--help`; the two duration flags keep the explicit `INTEGER`.

If you repaired a 0.35.5 install with `--with 'typer==0.26.8'`, drop the pin when you upgrade:

```sh
uv tool install --force 'beadhive[otel,github]==0.35.7'
```

The repository's own `uv.lock` stays on typer 0.26.8, because its dev-only SDK generator
(`openapi-python-client`) requires `typer<0.28`. The release extras smoke installs the wheel with
fresh resolution, so it is the check that runs the newest allowed typer before each publish.

## 0.35.5 → 0.35.6 — a typer cap (fresh installs of 0.35.5 and earlier are broken)

typer 0.29.0 (released 2026-11-09) removed a private module and an option parameter that `bh hq
authority` and `bh hq placement` build on, and every bh since 0.22.6 allowed any typer from 0.12
up. A fresh install of any of those versions therefore resolves typer 0.29 and fails on every
command except `bh --version` with `ImportError: cannot import name 'types' from 'typer._click'`.
An install made before 2026-11-09 keeps its older typer and works until it is reinstalled or
upgraded.

0.35.6 requires `typer>=0.12,<0.29` and changes nothing else: no new keys and no state change.
Upgrade, or repair an existing 0.35.5 install in place by pinning the last typer it was tested
with, keeping the extras you installed:

```sh
uv tool install --force 'beadhive[otel,github]==0.35.5' --with 'typer==0.26.8'
```

The release smoke now runs `bh --help`, `bh hq authority --help` and `bh hq placement --help` in
each install it checks, not only `bh --version` (which answers before the CLI is imported), so a
dependency release that breaks the CLI fails the release job before publication. 0.35.7 supports
typer 0.29 itself and lifts the cap (bh-q2a2k; see above).

## 0.35.4 → 0.35.5 — `outbox reopen`, faster batches, no `delivery` on a `duplicate-of`

### Reopen a GitHub issue on the operator's say (`outbox reopen`, bh-ih484)

0.35.3 closes the GitHub issue of a fixed, rejected or duplicate report, and a close that is wrong
(or one somebody else made) had no way back through bh. This release adds the `issue.reopen`
tracker operation behind `plugins.tracker-github.write.issue_reopen.enabled` (default `false`), an
`issue.reopen` operation kind in the outbox (its own digest, single-use grant and receipt) and one
new verb, `bh work outbox reopen <report> [--text T | --reply-file F] [--dry-run] [--json]`. The
PATCH carries only `state: open` and never the labels.

**A reopen is only ever the operator's explicit act.** Nothing drafts one on its own: `triage
apply` and `wake` do not. The verb drafts, for ONE report whose bound issue reads closed (closed by
anyone: the operator chose to), a reply carrying the reopen. Its text is `--text`, the contents of
`--reply-file` (either one must hold some text: blank is refused as `invalid_request`), or a short
template when neither is given. It refuses (a stable `reason` in `--json`) with the key off
(`reopen_disabled`), for an issue that is not closed or cannot be read (`reopen_not_needed`), and
while a reopen for the issue is already pending, unsent and unretired (`reopen_pending`, naming the
record: send it or `outbox discard` it first, so there is never a second one). `--dry-run` makes
every check and prints the planned reopen (`state: open`) and the reply text, writing nothing.
Nothing is approved or sent by the verb: review with `bh work outbox show <id>`, approve with `bh
work outbox approve <id> --op reopen:<digest>` (and `--op comment:<digest>` for the reply), and send
with `bh work outbox send-approved`.

**A reopen goes before its reply.** The reply's comment is refused (`reopen_not_ready`, before any
request) until the reopen is sent or retired, and the reopen is refused while another record of the
same issue still holds an unsent close. Per report the order, and the `send-approved` batch order,
is reopen, comment, labels, close. **Only `send-approved` guarantees that order across separate
records**: a question drafted on its own (`needs-info`) for a still-closed issue is a separate
record and is not held back by a pending reopen, so send the reopen first or use the batch.
Discarding the reopen retires its reply with it, and a report rejected or rerouted afterwards
retires its pending reopen and reply too.

The new verb is an additive wire change: the wire release moves from 2.24.0 to 2.25.0 (one new
operation, `work.outbox.reopen`); the intake outbox document keeps schema 1.

### Faster outbox, labels and intake commands (bh-25fvb)

Nothing to migrate: no record, receipt or document shape changes, and no new verb. What changes is
how often the work is done:

- **The intake lock's host check is about 1.9 s, not 13 s** (factory). The lock asked
  `guard_primary` and then `live_epoch` on every hold, and each re-ran the whole frame-eligibility
  evaluation; it now takes both from ONE evaluation (`guard.primary_epoch`), the lease
  `require_intake` just read is not read again, and the pure parts of an eligibility read are
  memoized: SSH key fingerprints (410 `ssh-keygen` processes per check before), the committed config
  carrier's validation, the HOST file inside one command, and the authority-expiry warning's read
  (skipped in trusted mode, at most once per 300 s otherwise). Refusals are unchanged.
- **Every one-shot `bh` command starts about 1 to 1.2 s sooner than on 0.35.3.** The operation
  catalog is no longer parsed quadratically at import (0.8 s), the config partition's leaf paths are
  found in linear time, and the stale-schema nudge reads `schema_version` from the config the
  command already loaded instead of fetching the SQL fleet snapshot a second time. On the factory
  `bh work outbox --help` went from about 5.1 s to 3.9 s and `bh work outbox show <id>` from about
  6.5 s to 5.3 s.
- **The batches pay per report, not per operation.** Under each hold a report is read once (the
  store session); `bh work outbox send-approved` sends a report's operations under one hold, and
  `bh work labels approve --batch` writes a report's approvals as one document write. Every
  operation still has its own digest, single-use grant, write-ahead and receipt.
  `bh work labels sync` now drafts inside the same batch scope, so
  `intake.external.outbox.batch_recheck_seconds` covers it too.

Modeled on measured latencies (`tests/test_intake_outbox_batch_perf.py`, `-m perf`) for the type
and Priority of 135 issues, with `batch_recheck_seconds: 300`: labels sync about 57 s (745 s
before), labels approve --batch about 46 s (1440 s), send-approved about 256 s (1770 s; 238 s with
the token cache below); a single send about 8 s (about 21 s).

**New opt-in key, default off:** `plugins.tracker-github.credential.per_invocation_cache` keeps the
first GitHub token resolved in memory for the rest of one command instead of running
`gh auth token` for every operation. It is the one exception to the never-cached credential: never
written or logged, and a token rotated mid-command is picked up by the next command. The host
daemon's discovery timer never caches, whatever the key says: it keeps its adapters for the
daemon's whole life, so it derives the token per operation as before. Set it only after every
host runs this release (see the rotation order below).

**Operator step after rollout:** once every host runs this release, set
`intake.external.outbox.batch_recheck_seconds: 300` at the factory's host scope (the default `0`
still checks the host on every hold, about 1.9 s each).

### A `duplicate-of` no longer carries `delivery` (bh-5kpwc)

`bh work triage apply --reviewed` linked a `duplicate-of` report to its canonical report's work
through the ordinary link, which wrote `delivery:pending` on the duplicate. The label projection
then published `bh:delivery/pending` on the closed duplicate's issue, and a later merge, release,
claim or notice could draft a milestone note for it, repeating the one the canonical report gets.
Now a `duplicate-of` link writes no `delivery` value (and clears one already there) and catches
nothing up; no milestone trigger drafts for a rejected report; and the label projection emits no
`bh:delivery/*` or `bh:progress/*` for one, so a `labels sync` drafts the removal of those labels.
A `tracks` link (`accept --work`, `--new-work`, `bh work link`) still writes `delivery:pending`. This
change adds no config key and no wire change.

**Repair reports already in this state.** List them first (the default writes nothing), then clear
the value, then draft the label removal on GitHub and review it as any label batch:

```sh
uv run python scripts/repair_duplicate_delivery.py --repo <hive checkout>
uv run python scripts/repair_duplicate_delivery.py --repo <hive checkout> --apply
bh work labels sync --include-closed
```

`bd set-state` cannot clear a dimension, so `--apply` removes the `delivery:<value>` label cache
entry with `bd label remove`; the bead's event history keeps the old value. Nothing is sent to
GitHub and no outbox record is written until an operator approves the label batch.

### Rotation order for both new keys (the 0.35.0 pattern)

This release adds two config keys, both default off:
`plugins.tracker-github.write.issue_reopen.enabled` and
`plugins.tracker-github.credential.per_invocation_cache`. An older host rejects either one
(`extra=forbid`), and fails closed on an `intake.outbox` document holding an `issue.reopen`
operation. So:

1. Install the release on **every** host that reads the hive's outbox (any host that runs
   `bh work outbox`, `bh work triage apply`, `bh work wake`, `bh doctor` or a merge / release hook
   on that hive).
2. Only then set either key in a shared config.

With `write.issue_reopen.enabled` unset nothing is read, drafted, approved or sent for a reopen;
with `credential.per_invocation_cache` unset every GitHub operation derives its token as before.

## 0.35.2 → 0.35.3 — close the GitHub issue after the reply and labels (switch default off)

`bh work triage apply --reviewed` closed fixed, rejected and duplicate reports in beads but left
their GitHub issues open. 0.35.3 adds the `issue.close` tracker operation behind
`plugins.tracker-github.write.issue_close.enabled` (default `false`) and an `issue.close`
operation kind in the outbox. With the switch on, apply drafts the close on the reply record
(`fixed` → `completed`, `reject` → `not_planned`, `duplicate-of` → `duplicate`; `needs-info` never
closes). Each close has its own digest, single-use grant and receipt: approve it with
`bh work outbox approve <id> --op close:<digest>` and send it with
`bh work outbox send <id> --kind close`. A close is refused (`close_not_ready`, before any
request) until the record's comment is sent, no other comment of the report is unsent (send or
discard a newer reply first), and the report's latest labels record is sent (an abandoned or failed
one needs a `bh work labels sync` first), so send per report in the order comment, labels, close.
The close PATCH never carries labels.

**`duplicate-of` changes whatever the key says.** While `intake.external.outbox.enabled` is on,
apply now drafts a reply for a `duplicate-of` report too (the reviewed `reporter_text`, or "This is
a duplicate of #N; the work is tracked there."), and every reply is drafted BEFORE the report is
linked or rejected, so a reply that cannot be drafted leaves the report untouched; the steps are
`draft reply, link, reject`. A rerun drafts the same reply once. With the outbox off (the default)
a `duplicate-of` is linked and rejected with no reply and no close, exactly as on 0.35.2.

`bh work outbox backfill-close [--dry-run]` drafts the close of every report already closed in
beads whose bound issue is still open and whose applied triage outcome was fixed, reject or
duplicate-of, on its latest reply. A report that never got a reply (a 0.35.2 `duplicate-of`, for
example) gets one drafted from the proposal's reviewed `reporter_text`, or the template apply uses
(`fixed` with the fix version computed now), with the close attached. It only drafts and never
drafts twice; approve both digests and send as above.

**A duplicate closes as a duplicate OF its canonical, and every `#N` a reply names is checked**
(bh-iamru). A `duplicate-of` close now names the canonical report's issue: the close's digest shows
`duplicate_of: <url>`, and the PATCH carries GitHub's `duplicate_issue_id` (one extra GET of the
canonical before the write; same switch, same grant). A canonical with no issue in the same
repository closes as a plain duplicate. `bh work triage check` and `apply --reviewed` now refuse a
`reporter_text` whose `#N` is not an issue of the bound repository (`mention_missing`), or whose
`#N` cannot be verified because no tracker with `issues.read` is bound (`mention_unverified`):
rewrite the text, or bind the tracker. One issue listing per run, only when a `#N` appears. A `#N`
that is another bound report is recorded in beads as a `relates-to` between the two reports.
GitHub issue dependencies and sub-issues stay unused: no bead edge means the same thing.

**Wire 2.23.0** (`docs/schemas/wire/v2.23.0/`): additive, the one new verb
`bh work outbox backfill-close`.

**Rotation order (the 0.35.0 pattern).** The new key and the new outbox operation kind both need
every host first: an older host rejects the key (`extra=forbid`) and fails closed on an
`intake.outbox` document holding an `issue.close` operation. So:

1. Install 0.35.3 on **every** host that reads the hive's outbox (any host that runs
   `bh work outbox`, `bh work triage apply`, `bh doctor` or a merge / release hook on that hive).
2. Only then set `plugins.tracker-github.write.issue_close.enabled: true` in a shared config.
3. Only then run `bh work triage apply --reviewed` or `bh work outbox backfill-close`.

With the key unset no close is drafted, approved or sent; the only change is the `duplicate-of`
reply above, and only while the outbox is on.

### The issue type and the Priority field, beside the labels (switches default off)

Type and priority reached GitHub only as `bh:type/*` and `bh:priority/*` labels. 0.35.3 adds the
`issue.type` and `issue.fields` tracker operations, each behind its own switch,
`plugins.tracker-github.write.issue_type.enabled` and `write.issue_fields.enabled` (default
`false`; each also gates reading the issue's type or field values), and the matching
`issue.type` / `issue.fields` operation kinds in the outbox. The type is set with
`PATCH /issues/{n}` carrying only `type`; a field value with
`POST /issues/{n}/issue-field-values` (field ids from one `GET /orgs/{org}/issue-fields`), which
keeps every other field. Both endpoints were checked against GitHub's REST reference.

With a switch on, `bh work labels sync` (and the `labels.on_transition` refresh) maps the bead's
type and priority, from the tracked work and falling back to the report, through
`intake.external.labels.issue_type.map` (default `bug`→`Bug`, `feature`→`Feature`,
`task`→`Task`, `chore`→`Task`) and `intake.external.labels.priority_field` (`Priority`; default
`P0`→`Urgent`, `P1`→`High`, `P2`→`Medium`, `P3`/`P4`→`Low`). An unmapped value, or one the issue
was not read for, is skipped with a note, never guessed. A difference is reported like label drift
and drafted on the issue's same `labels` record, so `bh work labels review` and
`bh work labels approve --batch <digest>` approve it with the labels, each operation with its own
digest, single-use grant and receipt. Send with `bh work outbox send <id> --kind type` and
`--kind fields`. Labels are unchanged: the `bh:type/*` and `bh:priority/*` labels are still
projected. Setting the type or a field needs the write role on the repository. Reading the
organization's fields needs `read:org` on a classic token; a fine-grained token or a GitHub App
needs the organization permission "Issue Fields" (read) for `GET /orgs/{org}/issue-fields` and the
repository permission "Issues" (write) for `POST .../issue-field-values` and the type's `PATCH`.

**Rotation order (the same 0.35.0 pattern).** An older host rejects the new keys (`extra=forbid`)
and fails closed on an `intake.outbox` document holding an `issue.type` or `issue.fields`
operation, so:

1. Install 0.35.3 on **every** host that reads the hive's outbox (any host that runs
   `bh work outbox`, `bh work labels`, `bh work triage apply`, `bh doctor` or a transition, merge
   or release hook on that hive).
2. Only then set `write.issue_type.enabled` / `write.issue_fields.enabled` (and any
   `intake.external.labels.issue_type` / `priority_field` override) in a shared config.
3. Only then run `bh work labels sync`.

With both keys unset nothing is drafted, read or sent for the type or fields, and a labels record
is byte-identical to one 0.35.2 wrote.

No new verb or option for these: `bh work outbox send|discard --kind` and `approve --op` accept
`type` and `fields`. The operation catalog moves to wire 2.24.0 only for `bh-pc9rf`'s new
`bh work outbox send-approved` verb (below).

### Faster outbox verbs and a one-process batch send

`bh work outbox show`, `approve` and `send <id>` now find a record through a local outbox-id index
(`<hive>/.bh/intake/outbox-index.json`, `bh-pc9rf`) and read ONE report instead of every report's
outbox. The index is only a cache: every answer is confirmed against the report's own document, a
miss scans once and rebuilds it, and deleting it is always safe. A one-shot `bh` verb also loads
the effective config once (one `outbox show` used to re-qualify the SQL fleet snapshot 7 times);
a config publish inside the same command drops that memo, and the long-lived `bh host` / `bh mcp`
never use it. Deriving a GitHub token now runs `gh auth token` alone and only on its failure
`gh auth status` (for the diagnostic), one subprocess per GitHub operation instead of two; the
token is still never cached. On the factory `bh work outbox show <id>` went from about 21 s to
about 8 s.

`bh work outbox send-approved [--kind comment|labels|type|fields|close] [--bead <id>]...` sends
every approved operation in one process and one store session, per report the comments, then the
labels, the type, the fields, then the close. Each operation still spends its own single-use grant
and writes its own receipt, and a refused or unknown one is reported while the rest go (the command
exits non-zero unless every operation was sent; a close whose comment did not go out is refused as
`close_not_ready`; losing the primary host stops the batch and reports what was sent).
`bh work labels approve --batch` runs on the same path. By default either batch still checks the
primary host and reads the epoch on every operation (about 13 s each on the factory). The new key
`intake.external.outbox.batch_recheck_seconds` (default `0`) opts a batch into reusing ONE check
for at most that many seconds; every operation still takes its own lock, grant and receipt. An
older host rejects the key (`extra=forbid`), so the factory sets it to `300` only after every host
runs 0.35.3. **Wire 2.24.0** (`docs/schemas/wire/v2.24.0/`): additive, the one new verb
`bh work outbox send-approved`.

## 0.35.0 → 0.35.2 — triage apply fixes and a hishel cap

0.35.1 was tagged but never published: hishel 2.0.0 (released the same day) fails githubkit's
import, and every githubkit allows it, so the release smoke of `beadhive[github]` failed. 0.35.2
carries 0.35.1's fixes plus `hishel<2` in the `[github]` extra. A fresh install of any earlier
`beadhive[github]` resolves hishel 2.0.0 and fails the same way; install 0.35.2, or add
`hishel<2` yourself.

No new keys and no state change. `bh work triage apply --reviewed` on 0.35.0 could leave a reject
half done (reply drafted, `intake:rejected` set, close refused because the reply was longer than
the 255-character close reason Beads stores) and refused needs-info questions whose comments the
analysis had read. On 0.35.2 rerun `bh work triage apply --reviewed`: it closes the half-rejected
reports without drafting their replies again and asks the questions. A proposal re-stored only to
move its `thread_seq` past a `thread considered` write needs no further change.

## 0.34.x → 0.35.0 — GitHub label projection and review-gated triage (switches default off)

0.35.0 adds two supervised features on top of intake and the outbox. The **label projection**
derives GitHub labels under one owned prefix (`bh:` by default) from the dimension registry and
keeps every bound issue's owned labels converged on bead state. **Review-gated batch triage**
stores an analyst's proposal on each report, records verifier verdicts, runs deterministic
pre-apply checks and applies only reviewed proposals. Every new capability is behind a switch that
defaults to **off**, nothing is sent without an operator's approval, and bh makes no LLM call, so
upgrading changes no behaviour until you turn something on.

**Wire 2.22.0.** The wire contract moves to 2.22.0 (`docs/schemas/wire/v2.22.0/`, `latest` in
`docs/schemas/wire/index.json`); the change is additive (two new `bh work` groups).

**New `bh work` verbs.** All refuse naming the key they need:

- `bh work labels sync [<report>|--all] [--include-closed] [--dry-run] [--prune-unmapped]`,
  `labels define [--dry-run] [--prune] [--approve <digest>]`, `labels review` and
  `labels approve --batch <digest>` (`intake.external.labels.enabled`; drafting and approving also
  `outbox.enabled` and `outbox.labels_enabled`). `define --approve` and `approve --batch` are
  operator-seat only, like `bh work outbox approve`.
- `bh work triage review --pending [--batch-size N] [--out DIR]`, `triage propose <report>
  <file|-> [--review-of <pass>]`, `triage check [--pending]` and `triage apply --reviewed
  [--dry-run] [--reroute-to <report>=<hive>]` (`intake.external.enabled`; `review` also
  `comments.enabled` and the tracker's `read.comments.enabled`). `apply` is operator-seat only and
  only drafts: replies and questions are sent with `bh work outbox`. `bh work intake` is unchanged.
- `--review-of` takes the review pass number (1, 2, ... in recording order); the batch skill's
  `B` and `C` are accepted for passes 1 and 2 of a proposal's first round.

**New config keys** (`docs/CONFIGURATION.md`): the `intake.external.labels` section (`enabled`,
`prefix`, `project`, `aliases`, `colors`, `overrides`, `on_transition`) and
`plugins.tracker-github.read.labels.enabled` / `write.label_definitions.enabled`. All switches are
`false`.

**Rotation order (bh-hmtjn pattern).** An older host rejects the new keys (`extra=forbid`) and
cannot decode an `intake.outbox` document holding the new `labels` record type (the issue label
changes `labels sync` drafts, with their own supersede group). So:

1. Install 0.35.0 on **every** host of the fleet, every host that reads a hive's outbox included
   (any host that runs `bh work outbox`, `bh doctor` or a merge / release hook on that hive).
2. Only then set the new keys in a shared config: `plugins.tracker-github.read.labels.enabled`,
   `write.label_definitions.enabled` (with `bh:` in `write.labels.owned_prefixes`) and
   `intake.external.labels.*`.
3. Only then run `bh work labels sync` (the first `labels` record), or turn on
   `labels.on_transition` (which drafts one on every transition).
4. Define the labels before the first sync: `bh work labels define`, review the plan, then
   `bh work labels define --approve <digest>` from an operator seat.

The triage proposal store (`intake.proposal`, a private document on the report bead) is new too
and only 0.35.0 reads it, so run the `bh work triage` verbs from 0.35.0 hosts.

## 0.33.x → 0.34.0 — the supervised GitHub triage loop (all new switches default off)

0.34.0 adds the supervised triage loop on top of intake and the outbox: it can read a bound
report's issue comments, ask the reporter for more information through a supervised reply, wait
for the answer, and tell the reporter how the tracked work is going. Every new capability is
behind a switch that defaults to **off**, and nothing is sent without an operator's approval, so
upgrading changes no behaviour until you turn something on.

**Wire 2.21.0.** The wire contract moves to 2.21.0 (`docs/schemas/wire/v2.21.0/`, `latest` in
`docs/schemas/wire/index.json`). Run the same release on every host before any new config
key is set (see below).

**New `bh work` verbs.** All are inert until their switch is on and refuse naming the key:

- `bh work thread show | ingest | considered`: read, ingest and mark-as-considered a bound
  report's comment thread (`comments.enabled`; `ingest` also needs
  `plugins.tracker-github.enabled` and `plugins.tracker-github.read.comments.enabled`). Reads only.
- `bh work needs-info <report> --ask <text>` and `bh work wake <report>` / `wake --all`
  (`needs_info.enabled`; `wake --all` also `needs_info.sweep`; the question also needs
  `outbox.enabled` and `comments.enabled`). The question is drafted as a supervised reply; it posts
  only after an operator approves it.
- `bh work investigate <report> (--work <id> | --new-work) [--remove]`: relate reproduction work
  to a report with an `investigates` edge that never fires delivery milestones and is separate from
  `tracks` (off unless `intake.external.enabled`).
- `bh work delivery <event>` notices: `started` (`milestones.draft_on_start`), `blocked` and
  `deprioritised` (`milestones.draft_on_blocked`, `milestones.draft_on_deprioritised`, each with a
  public `--reason`), plus `milestones.catch_up_on_link` for work that merged before it was linked.
  They only draft records in the outbox; they never move a dimension or complete a report.

**New config keys** (`docs/CONFIGURATION.md`): `comments.enabled`, `comments.deletion_confirmations`,
`comments.purge_deleted_bodies`, `comments.max_body_chars`, `needs_info.enabled`,
`needs_info.sweep`, `milestones.catch_up_on_link`, `milestones.draft_on_start`,
`milestones.draft_on_blocked`, `milestones.draft_on_deprioritised`. All switches are `false`.

**Do not use the new vocabulary before the fleet rollout (bh-hmtjn).** An older host rejects the
new keys (`extra=forbid`), the `intake:needs-info` label value (`bh label validate`) and an
`intake.outbox` document holding the new `started` / `blocked` / `deprioritised` records. So
until 0.34.0 is installed on every host of the fleet: set none of the keys above in a shared
config, do not run `bh work needs-info`, and do not apply `intake:needs-info` or the new
milestone events to any report.

The intake store keeps following `work.beads.route` (0.33.1): the new store operations behave the
same over the Beads service and over the `bd` CLI.

## 0.33.0 → 0.33.1 — `beadhive[github]` and `beadhive[xtdb]` install from PyPI

0.33.0 published `beadhive[github]` and `beadhive[xtdb]` extras that named unpublished
workspace packages (`beadhive-tracker-github`, `beadhive-beadlog-xtdb`), so
`uv tool install 'beadhive[otel,github]==0.33.0'` failed to resolve ("beadhive-tracker-github was
not found in the package registry"). 0.33.1 ships those plugin import packages
(`beadhive_tracker_github`, `beadhive_beadlog_xtdb`, `beadlog_xtdb`, each with its `plugin.json`)
inside the root wheel, like `beadhive-core`, and the extras now carry only the third-party
dependency: `beadhive[github]` is `githubkit`, `beadhive[xtdb]` is `psycopg[binary]` (LGPL-3.0).

What you need to do:

- **Installed the adapter with `--with ./packages/beadhive-tracker-github`** (the 0.33.0
  workaround)? Reinstall plainly; the `--with` is no longer needed and would shadow the wheel's
  copy:

  ```sh
  uv tool install --force 'beadhive[otel,github]==0.33.1'
  ```

- **Want the XTDB store?** `uv tool install --force 'beadhive[xtdb]==0.33.1'` (add `otel,github`
  as needed).
- **Bare install?** Nothing changes. `import beadhive` still never imports githubkit or psycopg,
  and no plugin is enabled by installing either extra.

A plugin that is **enabled without its extra** now refuses cleanly, naming the extra (for example
``install `beadhive[github]` ``), instead of failing later on an `ImportError`;
`bh plugin beadlog-xtdb doctor` reports the missing `psycopg` dependency. No config key, CLI verb or
wire format changed.

**Intake follows `work.beads.route`.** The intake verbs (`import`, `discover`, `intake`, `accept`,
`reject`, `link` and the rest) now follow `work.beads.route` like the work verbs, so under the
default `api` they need the hive's Beads service (`bh host beads start --hive <hive>`) or
`work.beads.route: api+cli-fallback`. `bh report` / `bh escalate` and `bh doctor`'s intake-hold
sweep stay on the `bd` CLI.

## 0.15.x → 0.16.0 — private state moves under the canonical roots

0.16.0 stops writing `.git/bh-validation-ledger.json` and `.bh/testreport/<tree>/` immediately.
Execution manifests and reusable green pointers now live below
`<git-common-dir>/bh/validation/`; raw artifacts and bounded per-tree summaries live below
`<hive>/.bh/validation/`. The legacy paths are read-only compatibility inputs in 0.16.x and
0.17.x. `bh doctor` names hives that still retain them. The fallback and warning may be removed
in **0.18.0**, but not before.

Per-worktree observability provisioning also moves from `.bh/otel.env` to
`.bh/observability/otel.env`. The loader checks the canonical file first and consults the legacy
file only when canonical state is absent; provisioning and self-healing never write the legacy
path. No manual copy is required. Re-provision the worktree (or let self-healing run with a live
collector), verify the canonical overlay works, then archive/remove `.bh/otel.env` during the
same bounded cleanup window. Both paths are covered by the local `.bh/` exclude, so a successful
upgrade leaves `git status --short` empty.

Migration is automatic, atomic, and best-effort. Readers ask the canonical path first and consult
only the exact bounded legacy input on a miss. A canonical write also promotes relevant old state.
The source stays untouched for rollback; deterministic imported run IDs and atomic summary/index
writes make retries idempotent. No Git ref, tracked file, validation subject, or published history
is rewritten.

| Legacy input | Canonical result | Authority after import |
|---|---|---|
| fresh exact `(tree, command hash)`, integer `rc=0` ledger row | completed run + green verdict pointer | reusable green under the old exact-match and TTL rule |
| stale zero or malformed row | retained as non-attesting history, or skipped if structurally unreadable | never green |
| ordinary nonzero ledger/triage row | completed red legacy run | exit-code evidence with explicit legacy provenance/confidence |
| `rc=143` | completed `none`, signal 15, reason `interrupted` | interruption, never code red or green |
| counts-only row or missing reports | manifest/summary with available counts | detail only; missing detail is not invented |
| multiple observed shas for one tree | capped `shas` metadata on the imported ledger run/pointer | metadata only; tree remains identity |
| per-tree fail→pass retries | canonical `.summary/<tree>/results.json` history | preserves identical-tree flake detection; imported green triage detail cannot attest |
| malformed file or unavailable canonical root | bounded miss / read-only fallback | fresh validation remains the safe path |

### Removal procedure (0.18.0 or later only)

1. Upgrade through a 0.16.x or 0.17.x release and exercise each retained tree (or let normal
   validation reads/writes promote it).
2. Run `bh doctor`; inspect any legacy-validation warning and confirm corresponding canonical
   manifests/summaries exist. A malformed legacy file may intentionally have no promoted record.
3. Archive the legacy paths outside the checkout if rollback evidence is required, then remove
   `.git/bh-validation-ledger.json`, `.bh/testreport/`, and any legacy worktree
   `.bh/otel.env`. Do not copy them into the canonical roots by hand.
4. Run one normal validation. It should use/write only canonical paths and leave `git status`
   unchanged. Keep the archive until the next successful release/merge boundary.

The source-code removal gate is tested: canonical writers may not recreate either retired path,
and fallback constants/warnings/documentation remain pinned through the two-minor window.

## The hub / HQ split — the aggregate leaves HQ (bh-89wxf)

**Who this is for:** anyone who has run `bh hq init`. HQ's Dolt database has been carrying two
different things — HQ's own authoritative `hq-`prefixed beads, and a per-host DERIVED
cross-hive aggregate that every host rebuilt wholesale and pushed. bd's rule is one database
per remote path, and since every mutation touches `updated_at`, a per-host wholesale rebuild
inside a replicated database is the maximal-conflict shape there is. The aggregate has moved
to the hub, where it belongs. Full reasoning: [HQ — Hub vs HQ](HQ.md#hub-vs-hq).

### What you must run

```sh
bh sync                            # builds the hub (rebuilds a legacy one automatically)
bh hq prune-aggregate              # dry run: how many hive-derived beads HQ is carrying
bh hq prune-aggregate --confirm    # delete them; HQ keeps its own hq- beads and fleet config
bh hq push                         # publish the now-single-purpose database
```

No Dolt surgery, and nothing to hand-edit. `bd delete` is an ordinary bd mutation, so the
cleanup replicates through `refs/dolt/data` — a second host picks it up on its next pull
instead of each host repairing its own copy. Nothing is lost: every pruned bead is a derived
copy of a bead that still lives in its own hive.

A hub minted before this change (bd prefix `hub`) is moved aside to
`~/.beadhive/hub.legacy-<epoch>` and rebuilt prefix-less on the next `bh sync`. It is renamed,
not deleted — delete it yourself when you want the disk back.

### What changed on the CLI

| Before | Now | Why |
|---|---|---|
| `bh hq bd …` — the cross-hive aggregate | `bh hub bd …` | two stores, two surfaces |
| `bh hq bd …` | HQ's OWN `hq-`prefixed beads | HQ is authoritative-only now |
| `bh hq intake` — fleet-wide inbox | `bh hub intake` | it was a cross-hive read wearing HQ's name |
| `bh hq intake` | HQ's own escalations | the surface names the scope |
| `bh hub …` (deprecated alias) | un-deprecated, means the hub | it is no longer an alias |
| `bh hq push --no-sync` / `--git-only` | **removed** | they only existed to dodge the aggregate refresh, which is gone |

`bh hq intake` prints a pointer to `bh hub intake`, so the rename doesn't strand a habit
mid-command.

## Ad-hoc PyPI → the managed path (any version)

Not tied to a release. This is for anyone who installed `bh` with `uv tool install` (or pipx or
pip). **STRONGLY recommended: move off immediately; it is no longer the path forward.** Move to
the native install (the release Rust `bh`), or to the Nix flake if you also want the pinned
toolchain. `bh doctor` tells you whether this applies to you: it reports the install plane, and
`pypi` means this section is for you.

**Native route (first choice):** `brew install beadhive/tap/beadhive`, the attested installer
script or cargo binstall ([INSTALL.md](../INSTALL.md#default-the-release-rust-bh)). No root and
no workspace move: sync (step 1), install, then remove the old copy (step 3). Keep `uv`: the
native `bh` fetches its Python payload with it.

**What the flake adds:** `bd`, `dolt`, `gh` and `git-workspace` become installed and
version-pinned together via `flake.lock`, instead of being whatever your machine happened to
carry. **What it costs:** nix, which needs root — see INSTALL.md's requirements before starting.

A host running a daemon or frame moves to the release pointer first (`bh host runtime stage`,
`switch`, `confirm`; see [HOST-RUNTIME.md](HOST-RUNTIME.md#bootstrap-a-host)).

**Docker is deliberately out of scope here.** The managed path means nix. The container image
is a different deployment shape with its own guide ([CONTAINER.md](CONTAINER.md)), not a step
on this route.

### The order matters, and it is a safety property

Do these in order. The reasoning is worth understanding, because someone who understands it
won't reorder it:

1. **Sync your beads first**, so nothing exists only on this machine. If a later step goes
   wrong, your work is already durable.
2. **Archive the old workspace second** (managed path only;
   skip it for the native route), while the old install still works. Archiving before
   installing means the old tree is intact if the new install misbehaves.
3. **Install the new `bh` third.** By now nothing is at risk.

### 1. Sync beads

```sh
bh sync            # every hive
bh hq push         # if you have an HQ remote; skips harmlessly if you don't
```

**Verify it landed** — not just that the command exited 0:

```sh
bh hive list       # every hive present and not reporting unsynced work
```

### 2. Archive the old workspace

**There is no single `bh` verb for this yet, and this guide will not pretend otherwise.**
The migration that turns an external workspace into the internal one is
tracked as `bh-cgcg.3` and is **not yet released**. Until it lands this step is manual:

```sh
# with everything synced above, move the old tree aside rather than deleting it
mv ~/workspace ~/workspace.pre-managed
```

Two verbs that look like they fit and do **not**:

- `bh host retire --backup` decommissions **a host** — it releases leases, deregisters this
  machine's manifest and pushes HQ. That is the right shape but the wrong scope: you are
  migrating a workspace on a machine you are keeping, not retiring the machine.
- The `git-workspace:import` skill covers the **opposite** direction — bringing an existing
  tree under management.

**Verify it landed:** the archived tree is still readable at its new path, and the beads you
synced in step 1 are still listed by `bh hive list`.

### 3. Install natively (or the flake), then remove the old copy

Follow [INSTALL.md](../INSTALL.md): the native route, or the flake for the managed path. After
the installer script or cargo binstall, add the `bh-mcp` link the plugin runs
(`ln -sf bh ~/.beadhive/bin/bh-mcp`, or in `~/.cargo/bin`).

**Never `uv tool uninstall` on a host that has adopted the release pointer**, even when the grep
below is empty: uv deletes the pointer's links `~/.local/bin/bh`, `bh-mcp` and `bh-host-daemon`,
because its receipt still lists them. The host has adopted if `ls -l ~/.local/bin/bh*` shows
links into `.beadhive` (or your `BH_HOME`), or `bh host runtime status` names a `current` release.

**Do NOT uninstall the old copy yet** either on a host with a daemon, a frame or any beadhive
unit while a unit, drop-in or link still depends on it: units (Frame Bridge, dolt `ExecStartPre`)
can still run the uv environment's python. Check
`grep -rn 'uv/tools/beadhive' /etc/systemd/system ~/.config/systemd/user`
(macOS: `~/Library/LaunchAgents`). Keep it too while you need the `github` or `xtdb` extra or
a `--with` plugin package; there is no native or flake replacement yet. A non-frame host runs
`bh host runtime adopt` (possibly with `--allow-unverified-launcher`) before `stage`, `switch`
and `confirm`; a frame follows the [adopt runbook](runbooks/adopt-release-pointer.md).

Otherwise remove the old copy so it does not shadow the new one on `PATH`, with whichever of
`uv tool uninstall beadhive`, `pipx uninstall beadhive` or `pip uninstall beadhive` matches.

**Verify it landed**, in a new shell:

```sh
bh --version
bh doctor          # install plane should no longer report pypi
bh setup check     # 4 of 4 on the flake; on the native route it lists what you install yourself
```

If `bh doctor` still reports the old copy, your shell is finding it first: check `PATH`, and for
the flake put `~/.nix-profile/bin` ahead of the old locations.

### 4. Point the workspace at the internal root

Once `bh-cgcg.3` lands this becomes a command. Until then, re-register your hives against the
internal workspace root as you would on a fresh machine — see
[ONBOARDING.md](ONBOARDING.md)'s git-workspace and hive-onboarding phases.

## 0.11.x → 0.12.0 — the validation ledger re-keys; every entry goes cold once

0.12.0 ships **Attested Green** — a re-keyed validation ledger plus the landing-boundary reuse
and `work.always_run` / `work.validate_subset` tuning it enables. Full design:
[design/attested-green-adr.md](design/attested-green-adr.md); the two new operator-facing keys
are documented in [WORK.md](WORK.md#configuration) and shipped in `config.example.yaml`.

**What changes on disk, and why you'll notice:** the ledger's key shape moves from
`(commit sha, cmd hash)` to `(tree hash, cmd hash)` (attested-green-adr.md, "Consequences").
An old-shape entry can never match a new-shape lookup, so **every entry your ledger already
holds goes cold the moment you upgrade** — there is no migration, because there is nothing to
migrate a sha-keyed row *into*. The first validation for each `(tree, command)` pair you hit
after upgrading pays the full run again; every one after that is a normal reused hit, same as
before.

**This is expected and self-healing, not a regression** — it happens exactly once per
`(tree, command)` you still care about, and it's the same "harmless and self-healing"
degradation the ledger already handles for a TTL expiry or a size-cap eviction, just all at
once instead of trickling in. If the release that advertises skipping redundant validation
seems to be re-running everything right after you install it, this is why.

Nothing to do here — no flag, no migration command. If you want to confirm it for yourself,
inspecting `<hive>/.git/bh-validation-ledger.json` will show old sha-keyed rows aging out
under the existing TTL/cap eviction rather than being read back.

## 0.7.x → 0.8.0 — the store engine moves to bd's shared dolt server

0.8.0 changes **where a hive's beads physically live**. Until now every hive ran bd's *embedded*
Dolt engine: an in-process engine under the repo's own `.beads/embeddeddolt/`, holding an
exclusive file lock for as long as a command ran. 0.8.0 makes **bd's own shared
`dolt sql-server`** — one server per host, spawned and supervised by `bd`, on `127.0.0.1:3308` —
the default for newly onboarded hives, and ships a verb to move the hives you already have. The
decision and the measurements behind it are in
[dolt-server-mode-adr.md](design/dolt-server-mode-adr.md); the two-things-called-"server"
distinction is [DOLT.md](DOLT.md).

> **Nothing moves on its own.** Installing 0.8.0 migrates no existing hive. Everything you have
> keeps working exactly as it did, embedded, until you run `bh hive migrate-storage` yourself
> (§4). If you stop reading here, you have lost nothing and broken nothing.

### 1. BEHAVIOR CHANGE: newly onboarded hives are born on the shared server

`bh hive init`, `bh hq init`, and the legacy hub now init straight onto the shared server —
across all three `bd init` paths (furnished, bootstrap-from-`refs/dolt/data`, and
zero-footprint). Two facts are persisted rather than left to an environment variable:
`dolt_mode: "server"` in the hive's `.beads/metadata.json`, and `dolt.shared-server: true` in
its `.beads/config.yaml`.

Zero-footprint stays zero-footprint — server mode adds no tracked artifact, no extra commit.
Nothing about publishing changes either: issue history still travels as `refs/dolt/data` on
each repo's own git remote. Storage mode is a *local engine* choice, not a change of where your
data lives for anyone else.

### 2. Existing hives stay embedded until you say otherwise

The idempotent "`.beads/` already exists" skip in onboarding returns before any server-mode
wiring runs, so re-running `bh hive init` on an embedded hive leaves it embedded. This is
deliberate: moving a store is `bh hive migrate-storage`'s job and never a side effect of
re-running onboarding.

You can therefore run a mixed fleet indefinitely. `bh doctor`'s store-engine section reports
each hive's mode, and — for hives on server mode only — probes the endpoint, because server
mode is the first storage mode that can be *down*
([dolt-store-engine-liveness-adr.md](design/dolt-store-engine-liveness-adr.md)).

### 3. Prerequisites

- **Beads v1.3.0-rc.1 or newer**, which supports shared-server mode and embeds the Dolt
  v2.2.0-era transport fix. The managed Nix path pins that RC exactly. The same build
  requirement as [§11 below](#11-requirement-your-bd-build-must-embed-dolt--220) applies here
  for the same reason, and more sharply: migration moves whole stores.
- **Free disk during the move, not after it.** Migration takes a verified Dolt-native backup
  *before* it touches anything, restores that into the server-side database, and moves the old
  store aside rather than deleting it — so mid-run a hive briefly occupies roughly **3×** its
  store size (old store + backup + new server-side copy). HQ at 1.6 GB is the one to plan for.
- **`bh setup check` green**, so you are not diagnosing an unrelated dependency mid-migration.

### 4. The migration, end to end

`bh hive migrate-storage` is the verb. It is *not* `bh hive migrate` — that one is the
`ws`→`bh` rename (markers, hooks, skills), a completely different axis that happens to share a
word.

```sh
bh hive migrate-storage --dry-run              # whole fleet: sizes, target paths, nothing changes
bh hive migrate-storage beadhive --dry-run     # one hive
bh hive migrate-storage beadhive --confirm     # apply, one hive — start here
bh hive migrate-storage --confirm              # apply, whole fleet (Factory HQ last)
```

A real run refuses without `--confirm`. Per hive it does: **verified backup → migrate →
verify → report**, and it stops at the first step that cannot be verified:

- **Backup, two levels, both verified before anything destructive.** A portable JSONL export
  (line count cross-checked against `bd status`'s own issue count) plus a Dolt-native backup
  taken *over the connection* — the only format that restores into a *different* engine mode.
  A tarball of `embeddeddolt/` is not that format; nothing in a running SQL server reads a
  directory by that name. If either level cannot be verified, the hive is not migrated.
- **Verify means readable AND complete**, not "the command exited 0": the store re-opens, the
  issue count matches pre-migration exactly, a schema version is recorded, and the persisted
  `dolt_mode` really says `server`. An engine/metadata disagreement is a **failed** migration,
  not a warning — that silent drift is the specific failure this verb exists to prevent.
- **One migrator per hive**, enforced by a lock file (stale locks are reclaimed, not waited on
  forever). Two concurrent migrators against one remote-backed database fork the schema
  silently and unrecoverably.
- **Fleet-wide runs are resumable and per-hive isolated.** Outcomes are recorded in
  `~/.beadhive/storage-migrate-state.json` as each hive finishes, so a killed run picks up
  where it stopped rather than at hive 1, and one failure never strands the other 21. Factory
  HQ goes last, on purpose: it is the largest store and the hardest case.

Afterwards, each hive's database lives under `~/.beads/shared-server/dolt/<database>` (honoring
bd's own `BEADS_SHARED_SERVER_DIR` if you set it). Confirm with `bh doctor` or
`bh hive ready`.

### 5. Rollback, precisely

Two different one-way-ness questions get confused here, so state them separately:

- **Storage-mode migration is REVERSIBLE.** embedded → shared and back is `bd backup` /
  `bd backup restore`, full Dolt commit history preserved in both directions. The verb prints
  this before it does any real work.
- **bd-binary schema migration is NOT.** Beads v1.3.0-rc.1 upgrades this hive's schema one way
  from v62 through v66. Designate one migrator for each remote-backed store: it must run the RC
  first, publish the resulting Dolt state, and every other host must update before opening that
  store. Do not run any older Beads binary after the v62→v66 migration: releases through v1.2.2
  understand only schema v53 and cannot safely reopen it. This is orthogonal to storage mode —
  it closes when the designated migrator upgrades `bd`, not when it moves the store.

### 6. BEHAVIOR CHANGE: `backup.enabled` is set true on every migrated hive

`bd`'s auto-backup defaults **on** in embedded mode when a git remote exists and **off** in
server mode (upstream's reasoning: many clients on one shared server each registering a
same-named backup remote and full-syncing would be a self-amplifying storm). Migrating without
correcting that would quietly leave a hive less durable than it was found, so the verb sets
`backup.enabled: true` explicitly as part of migrating — including on hives it finds already
migrated, which is how a partially-applied earlier run gets healed.

**Policy update (`bh-eu0oi`, 2026-09-27):** that behavior was reversed after per-worktree backup
stores caused large duplicate copies and blocked safe worktree pruning. Current onboarding and
storage migration do not enable scheduled backups. An existing explicit `backup.enabled: true`
is preserved; a new shared-server hive remains at bd's OFF default. The migration's one-time
verified safety backup is unchanged.

### 7. What it buys, and what the numbers actually say

All measured on one machine, 2026-08-03. Quote them with their caveats or not at all:

| | embedded | shared |
|---|---|---|
| 5 readers + 1 writer, median of 3 (`bh-u562.1`) | 3.456 s | **0.720 s** |
| engine-open + query, A/B on identical cloned data ([`bh-00cq`](spikes/bh-00cq-external-dolt-sql-server.md)) | 187 ms | **55 ms** (−71%) |
| cold 306 MB clone from the production remote (`bh-00cq`) | hung past 240 s | 10 s |
| fleet disk, 22 hives × `.beads/embeddeddolt` | ~2.8 GB | reclaimable (§8) |

**The caveats, from the spike that produced the numbers:**

- The 187 ms → 55 ms A/B used a **300 MB store — the least favourable case for server mode**,
  not the best. It is engine-open + query with `bd`'s own 63 ms process spawn subtracted; raw
  wall-clock improvements were 48–69% by verb. Embedded latency tracks store size while a
  server holds the store open, so larger stores should gain more — but *that is an inference
  from two runs, not a measurement*.
- **Concurrency is unmeasured** in that A/B. The 5-readers-1-writer row above is a separate
  measurement, and the fleet-wide resource argument (19 embedded engines vs one server under
  simultaneous load) remains untested at fleet scale.
- The ~2.8 GB is this operator's fleet — 22 hives, worst offenders 864 MB (beadhive), 825 MB
  (workspace), 343 MB (homelab), and HQ alone at 1.6 GB. Yours will differ. `--dry-run` reports
  your real per-hive sizes before you commit to anything.
- Bootstrap cost is a wash (11 s embedded vs 9 s server for the same payload). Server mode
  costs nothing on first sync.

### 8. What's safe to delete — and why the disk isn't free yet

**Migrating does not reclaim a byte.** The old store is *moved aside*, never deleted:
`.beads/embeddeddolt/` becomes `.beads/embeddeddolt.pre-migrate-<UTC timestamp>/`. That is
deliberate — it keeps the pre-migration store recoverable by hand, and it keeps
"is this hive embedded?" answering correctly for everything else in `bh`. It also means the
~2.8 GB is still on disk until you remove those directories yourself.

Once `bh doctor` reports the hive on server mode and you have used it for long enough to trust
it:

```sh
du -sh <hive>/.beads/embeddeddolt.pre-migrate-*      # look before you delete
rm -rf <hive>/.beads/embeddeddolt.pre-migrate-*      # this is where the disk actually comes back
```

> **On a furnished hive, check `git status` first.** `.beads/.gitignore` ignores
> `embeddeddolt/` by exact name, so the moved-aside `embeddeddolt.pre-migrate-*` is **not**
> covered by it and will show up as untracked files in a hive whose `.beads/` is tracked. Do
> not commit it. (Zero-footprint hives are unaffected — all of `.beads/` is excluded there.)

Also safe to prune, once you are done migrating:

- **`~/.beadhive/storage-migrate-backups/<hive>/<timestamp>/`** — the pre-migration backups
  (JSONL export + Dolt-native). These are your rollback material for §5; keep them until you
  are certain, then delete them. They are artifacts, never the only copy of anything.
- **`~/.beadhive/storage-migrate-state.json`** — the resume ledger. Deleting it only makes the
  next fleet run re-examine every hive (each is idempotent, so that is safe, just slower).
- **`~/.beadhive/storage-migrate-locks/`** — per-hive lock files, reclaimed automatically when
  stale. Remove only if no migration is running.

Nothing in §"What's safe to delete, and what must never be copied" for 0.7.0 changes:
`~/.beadhive/host.yaml` is still machine-local forever, and `~/.beadhive/hq/` is still durable.

## 0.6.0 → 0.7.0 — Factory HQ, the multi-host model, and the fleet/host config split

0.7.0's real subject is **multi-host**. Before this release, "the machine `bh` runs on" was
implicit and untracked; every host quietly assumed it was the only one. 0.7.0 makes the host a
first-class concept with its own identity, its own manifest, and a write fence — and Factory HQ
graduates from a local cache into the fleet's durable, remote-backed store. None of that is
visible from a version number, and it changes what's on disk enough that this is a guide, not a
changelog entry.

> **Breaking change, read this first:** `bh backup <dest>` is now `bh backup export [dest]`.
> See [§6](#6-breaking-change-bh-backup-is-now-bh-backup-export) below — this is the one thing
> in 0.7.0 that breaks existing muscle memory or a script.

**If you only ever run `bh` on one machine and never touch `bh hq`/`bh host`,** almost none of
this changes your day-to-day: `guard_primary` (§1) only refuses a write when a host *lease*
exists naming another host, and a factory that has never adopted anything has no lease at all —
single-host stays single-host, functionally unchanged. What still applies to you regardless:
the `bh backup export` rename (§6), and the fact that your first `bh hq init` will write real
disk (§5) the moment you decide to stand one up.

### 1. The multi-host model

A **host** is one `~/.beadhive` config home (usually one machine). 0.7.0 gives it four new
pieces of state, all covered in depth by
[`docs/design/multi-host-model-adr.md`](design/multi-host-model-adr.md):

- **Host identity — `~/.beadhive/host.yaml`.** A `host_id` (UUID) plus a cosmetic `label`,
  minted once by `bh config init` and **never regenerated, never synced, never copied to
  another host** — it is this machine's identity, not fleet truth. A hostname rename never
  changes it.
- **Per-host manifests in HQ — `hosts/<host_id>.yaml`.** Once a host registers
  (`bh host init` / `bh host provision`), its role (`executor` / `transient` /
  `viewer`) and identity mechanism are recorded in Factory HQ, so `bh host list` can render the
  whole fleet's roster from one place.
- **The host lease + epoch fence.** Exclusive-write arbitration for a hive between hosts, split
  across two refs: a **lease** at `refs/bh/lease/<prefix>` in HQ (who *should* be primary —
  schedule, TTL, `bh host list`), and a **fence** at `refs/bh/epoch` beside the hive's own data
  (who *may* write — enforced atomically with the push). You manage this indirectly through
  `bh host adopt <hive>` / `bh host release <hive>` / `bh host packup`; you never touch either
  ref by hand.
- **`guard_primary()`.** The check every write verb (`bh work assign|claim|start|submit|merge`,
  `bh plan file`) now runs before mutating a hive: refuse if this host isn't the hive's leased
  primary. Reads (`ready`, `list`, `show`, `brief`, `sync`) are never gated. Critically: **an
  absent lease means "unconfigured", not "someone else's"** — until you `adopt` a hive from
  some host, every host may write it, exactly like before 0.7.0.

The practical upshot: multi-host is opt-in. Nothing forces exclusivity onto a single-machine
setup; it switches on the moment a *second* host adopts a hive you also work on.

### 2. Factory HQ

Factory HQ (`~/.beadhive/hq/`) is the fleet's durable, remote-backed store — full details in
[HQ.md](HQ.md). The verbs that matter for an upgrade:

| Command | Does |
|---|---|
| `bh hq init [--create] [--dry-run]` | `bd`-init the local HQ store (first run only). Only with `hq.remote` set or `--create`: take a verified pre-push backup, scaffold `fleet.yaml`/`workspace.toml`/`hosts/`, then wire + push the remote. `--create` makes the remote as a private, empty repo when it doesn't exist yet. |
| `bh hq clone` | Bootstrap a **second** host with no local HQ: clone `main`, hydrate bead state from `refs/dolt/data`, register the `local/factory/hq` identity. Refuses if `~/.beadhive/hq` already exists — never clobbers. |
| `bh hq push [--dry-run]` | Git mode commits/publishes tracked HQ config and HQ-owned Beads; SQL mode publishes only HQ Beads state. It never refreshes the hub aggregate; run `bh sync` for that. |
| `bh hq status` | Read-only ahead/behind for both halves against the wired remote. |
| `bh hq restore [--list] [--from DIR] [--level auto\|tar\|jsonl] [--dry-run] [--confirm]` | Restore HQ from a pre-push backup — `--level tar` replaces the Dolt store, `--level jsonl` upserts the portable export (works even with no readable store). |

The first `bh hq init` on a real fleet is not a cheap operation — see §5 before you run it.

### 3. The fleet/host config split

A flat `~/.beadhive/config.yaml` — the only shape that existed before 0.7.0 — mixed fleet-wide
truth (`orgs`, `dimensions`, `work.validate_cmd`, `managed_repos`, …) with host-local truth
(`worktrees.path`, `otel.*`, `work.identity`, `hq.remote`, …) in one file. 0.7.0 splits that
partition into two files that `config.load()` deep-merges at read time: `fleet.yaml` (inside
`~/.beadhive/hq/`, identical on every host) as the base, with the host's own reduced
`config.yaml` merged over it. Which key belongs to which side is *data*
(`config_partition.py`'s `FLEET_PREFIXES`/`HOST_PREFIXES`), not a branch you have to reason
about by hand. Full schema in
[CONFIGURATION.md — Fleet + host config](CONFIGURATION.md#fleet-host).

**This matters for exactly one host, and it's a one-time step:**

- **The host that FOUNDS a fleet** (the first one to run `bh hq init`) must also run
  `bh config split` — see [the walkthrough](#the-upgrade-end-to-end) below. `bh hq init` writes
  `fleet.yaml` from a
  snapshot of your *current* resolved config, but it never rewrites your own `config.yaml` to
  drop the now-duplicated fleet keys; left alone, the next `config.load()` sees the same
  fleet-classified keys on both sides and raises a `ConfigError` naming every offending key.
  `bh config split` is what actually reduces your file, and it's idempotent — a config with
  nothing fleet-shaped left in it is a clean no-op on re-run.
- **A host JOINING an existing fleet needs no manual split at all.** `bh hq clone` — and
  `bh host provision`, which calls it — reconciles the host config automatically: it drops the
  stale fleet-shaped keys your local template left behind (never merging them anywhere; the
  freshly cloned `fleet.yaml` is authoritative) and **reports what it dropped**. This is the
  direction that matters for almost every upgrading host, and it needs zero operator action.

Don't run `bh config split` on a joining host "just in case" — the two directions move keys
opposite ways (split *publishes* your leaves into `fleet.yaml`; clone's reconciliation *drops*
your stale copies), and a joining host has nothing of its own worth publishing.

### 4. Host lifecycle

New verbs to adopt/decommission a host, and — the part that's easy to get wrong — **two of them
sound almost identical and are not**:

| Verb | Scope | Does |
|---|---|---|
| `bh host provision --role <role> [--auto] [--dry-run]` | new host | The whole adoption path in one idempotent, resumable call: `config init` → `git workspace update` → take the stated `hq.remote` → `hq clone` (auto-reconciling, per §3) → `host init` → per-hive `bead sync` → fix `.beads` permissions → verify. Every step probes before acting, so re-running against partial state is always safe. **Prerequisite:** `bh setup check` — see §10. |
| `bh host init --role <role>` | this host | Mint/write just this host's own manifest into HQ (`hosts/<host_id>.yaml`). What `provision` calls internally as one of its steps. |
| `bh host lease adopt <hive> [--force]` | this host, one hive | Become primary for `<hive>`: fence its remote, then lease it in HQ. |
| `bh host lease release <hive>` | this host, one hive | Yield this host's lease for `<hive>` (a tombstone; the epoch survives). |
| `bh host lease release --all` | this host, every hive | Release every lease this host currently holds — the "I'm switching machines" ritual. |
| **`bh host retire [--dry-run] [--backup] [--confirm] [--purge]`** | **HOST-LOCAL** | Decommission **THIS host only**: one SAFE/NEEDS_BACKUP/BLOCKED verdict across every hive, worktree, held lease, and HQ, then release leases → sync+push every hive → reclaim local clones/worktrees → deregister this host's manifest → push HQ. **Never touches `managed_repos`/fleet registration** — the fleet still has every hive after this runs, just not on this machine. |
| **`bh host rm <host_id> [--dry-run] [--confirm] [--force]`** | **FLEET-WIDE** roster entry | Unregister an *orphaned* manifest from HQ (e.g. a wiped-and-rebuilt host whose old entry never self-cleared). Registry-only — no clone, worktree, or history is touched. Requires `--confirm`; `--force` additionally bypasses the live-lease and recent-last-seen guards. |

And the hive-level counterparts — where the scope distinction is the single easiest thing to
get catastrophically wrong, because the verb names are so close:

| Verb | Scope | Does |
|---|---|---|
| **`bh hive rm <id>`** | **FLEET-WIDE** | Unregister a hive from `managed_repos` — shared fleet truth, so **every host loses this hive**, not just this one. Registry-only; leaves `.beads`/the clone intact. |
| **`bh hive retire <id> [--dry-run] [--backup] [--confirm] [--purge]`** | **FLEET-WIDE** | Guarded teardown: assess → backup-or-consent → worktree teardown → soft-archive the clone → unregister. The unregister step is the same fleet-wide `managed_repos` drop as `rm`, even though the clone/worktree teardown only touches this host. |
| **`bh hive reclaim <id> [--dry-run] [--backup] [--confirm] [--purge]`** | **HOST-LOCAL** | The *host-local-only* twin of `retire`: identical assess → backup-or-consent → worktree teardown → soft-archive, but **never unregisters** — `managed_repos` (and every other host's copy) is left untouched, so the hive stays registered for the fleet. Use this when only this host no longer wants a local copy. |

If you want to stop working on a hive from *this laptop* but keep it live for the rest of the
fleet, that's `bh hive reclaim` or `bh host retire` — never `bh hive rm`/`bh hive retire`, which
take it away from everyone.

### 5. Backups and disk

0.7.0 starts writing backups nobody asked for by name — they're a safety net, but they consume
real disk, and nothing pruned them before this release. Three independent roots, each with a
different owner and retention policy (full design:
[backup-retention-boundary-adr.md](design/backup-retention-boundary-adr.md)):

| # | Root | Written by | When | Default retention |
|---|---|---|---|---|
| 1 | `~/.beadhive/hq-backups/<date>/` | `bh hq init`, before HQ's first remote push | once, per remote-wiring event | keep newest **5** dated dirs (`backup.hq_keep`), auto-pruned right after each new verified backup |
| 2 | `<hive>/.beads/backup/` | `bd`'s own Dolt-native backup | periodic, `backup.interval` (bd's own timer) | rotate past **500 MB** (`backup.hive_cap_mb`), keep **3** generations (`backup.hive_rotate_keep`) — operator-invoked, not automatic |
| 3 | `~/.beadhive/backups/<provider>/<org>/<repo>/` | `bh backup export` | manual, ad hoc | overwritten each run — no history to prune |

**A real first `bh hq init` wrote 744 MB** (a 743,894,216-byte Dolt tarball plus a 5,504,318-byte
JSONL export) into `hq-backups/` on one run, with no pruning at the time. On a real, already
populated fleet, `bh backup usage` reported **1.4 GB across 21 backup roots** — mostly root #2,
which grows continuously with every commit until you rotate it. Don't let a full volume be how
you find out:

```sh
bh backup usage              # size + policy for all three roots, this host
bh backup usage --json       # machine-readable
bh backup reclaim --dry-run  # preview what a reclaim would free, all roots
bh backup reclaim --root cache --dry-run   # show SUPERSEDED vs RETAINED per-hive caches
bh backup reclaim --root cache --confirm   # remove only caches superseded by local .beads
bh backup reclaim --root hq --confirm            # prune HQ's dated dirs to backup.hq_keep
bh backup reclaim --root hive --confirm          # rotate the CURRENT hive's bd backup once over cap
bh config set backup.hq_keep 3                   # keep fewer HQ snapshots
bh config set backup.hive_cap_mb 200             # rotate a hive's bd backup sooner
```

`bh backup reclaim --root hive` needs `--confirm` to actually mutate (it rotates bd's live
backup destination via bd's own sanctioned lifecycle verbs, never chunk-store surgery) —
`--dry-run` previews with zero writes either way.

### 6. BREAKING CHANGE: `bh backup` is now `bh backup export`

Pre-0.7.0, `bh backup [dest]` was a bare command that wrote the JSONL interchange mirror.
0.7.0 needed `usage`/`reclaim` as proper subcommands of the same top-level name, and a
positional-argument-vs-subcommand parse conflict makes a hybrid "bare action, but also a
subcommand group" shape actively ambiguous — so `bh backup` is now a **group**, and the old
bare invocation is a subcommand:

```sh
# before 0.7.0
bh backup                 # exported the JSONL mirror
bh backup ./some/dest     # exported to an explicit destination

# 0.7.0 and later
bh backup export                 # same behavior, new name
bh backup export ./some/dest     # same behavior, new name
```

**If you have a script, alias, or cron job that calls bare `bh backup`, it now does nothing
useful** (`bh backup` with no subcommand just prints help) — update it to `bh backup export`.
This is pre-1.0 (`major_version_zero = true`), so a CLI rename is a MINOR version bump per this
project's own versioning convention, not something a major-version gate would have caught.

### 7. BREAKING CHANGE: `bh hive rm` now requires `--confirm`

`bh hive rm` drops the hive from `managed_repos` — **fleet truth**, so every host loses it, not
just the one running the command (see §4). Before 0.7.0 it took no flags at all and performed
that drop immediately: it printed a warning naming the consequence on the line *before* the
mutation, which announced the outcome at the moment you could no longer prevent it.

It now matches every sibling destructive verb:

```sh
bh hive rm <id> --dry-run    # preview; changes nothing
bh hive rm <id> --confirm    # perform the fleet-wide unregister
bh hive rm <id>              # refuses, exit 1
```

This closes an asymmetry rather than inventing a rule: `bh hive retire` runs the *identical*
`registry.unregister` as its final step and has always gated it behind `--confirm`. The same
fleet-wide drop was protected in one verb and unprotected in the other.

Both the refusal and `--dry-run` print the `bh hive add` invocation that would restore the
entry. `rm` is recoverable — but only while you still know the provider/org/repo/prefix/kind,
which is exactly what unregistering takes away.

**If you have a script calling `bh hive rm`, add `--confirm`.**

### 8. BREAKING CHANGE: `bh host` verb renames

Two renames land together, both inside the `bh host` group that is itself new in 0.7.0 — so
these only affect you if you were tracking pre-release builds.

**`bh host remove` is now `bh host rm`, and requires `--confirm`.**

`rm` is the decided spelling for "unregister one entity" across the whole CLI
(`bh hive rm`, `bh worktree rm` — see the verb model in
[`design/cli-mcp-naming-conventions-adr.md`](design/cli-mcp-naming-conventions-adr.md) §5b-i);
`remove` shipped against that convention and is corrected before it sets. It also picks up the
same `--dry-run` / `--confirm` gate every other teardown verb carries, and the old `--yes`
(self-removal) folds into `--confirm` — the two flags asked the same question at different
scopes:

```sh
bh host rm <host_id> --dry-run    # preview the plan; changes nothing
bh host rm <host_id> --confirm    # perform the fleet-wide unregister
bh host rm <host_id>              # refuses, exit 1
```

`--force` is unchanged and still separate: it bypasses the live-lease and recent-last-seen
guards, and `--confirm` never implies it.

**The lease verbs moved under `bh host lease`, and `packup` is gone.**

| Before | Now |
|---|---|
| `bh host adopt <hive>` | `bh host lease adopt <hive>` |
| `bh host release <hive>` | `bh host lease release <hive>` |
| `bh host packup` | `bh host lease release --all` |

Their object is a *lease* — a renewable, time-bounded claim over a hive — not the host. Flat,
`bh host release` sat next to `bh host retire` and read as its milder synonym when one is
reversible and the other terminal, and `bh host adopt <hive>` took a hive argument in a group
where every other verb takes a `host_id`. `packup` disappears because fan-out is spelled
`--all`, never its own verb name.

**All three old spellings keep working as hidden aliases**, so scripts do not break; they are
just off `--help`. Prefer the new forms in anything you write from here.

### 9. BEHAVIOR CHANGE: onboarding no longer installs the pre-push fence hook

`bh hive init` / `bh hive onboard` used to furnish a `pre-push` git hook in every hive — the
multi-host fence's early refusal. **They no longer install anything.** It is now opt-in:

```sh
bh hive hook install [HIVE_ID]     # install the fence shim for one hive
bh hive hook pre-push [HIVE_ID]    # the hook contract itself, for your own dispatcher
```

Two reasons, and the second is the one that matters.

**It is not enforcement.** Current bd forces `core.hooksPath=/dev/null` in its Dolt transport,
so this hook does not run for `bd dolt push`. Managed publication now reserves
`refs/bh/epoch` by remote CAS before bd and verifies the same ticket afterward. That rejects a
stale host before data, but it is not atomic with bd's opaque push; `bh doctor` exposes the
CAS→push window and raw-bd bypass. The hook remains only a compatibility/diagnostic entrypoint.

**The old default was already failing quietly.** The installer is deliberately
non-destructive: finding a `pre-push` it did not write, it skips and reports
`"skipped (custom hook present)"`. So every hive whose operator used *any* hook manager already
had no fence, while appearing to have one. Opt-in replaces a silent partial default with an
explicit choice.

If you want the early refusal, run `bh hive hook install` per hive. **Re-run it after the
first `bd dolt push`** on a fresh hive: with bd's embedded engine the push that carries
`refs/dolt/data` originates in a transport repo bd creates lazily, so before that there is
nothing to install into (the verb says so rather than failing).

Already-installed hooks keep working untouched — they are simply never created or refreshed
again unless you ask. If you use a hook manager (lefthook, husky, pre-commit), prefer wiring
`bh hive hook pre-push` as a job instead; it reads git's ref list on stdin and exits non-zero
to refuse, so any dispatcher can call it. See
[`design/hooks-as-functionality-adr.md`](design/hooks-as-functionality-adr.md).

### 10. `bh setup check` — a prerequisite `bh host provision` doesn't announce

Nearly every `bh` verb is gated behind a passing post-install dependency cache (`setup`,
`config`, and `doctor` are the only exemptions) — on a fresh host that has never run the check,
`bh host provision`, the recommended entry point for adopting a new host, refuses before doing
anything:

```text
✗ `bh host` requires setup — run `bh setup check` first.
  Skip with BH_SKIP_SETUP_CHECK=1 (debug bypass).
```

Running `bh setup check` once clears it (cached from then on), so it's a required first step,
not a dead end — but neither `provision`'s own 8-step plan (which starts one step later, at
`config init`) nor most written adoption sequences say so up front. This was found the hard way
during the 0.7.0 release-readiness pass and is tracked as a documentation/UX gap
([bh-1kzc](design/0.7.0-release-readiness.md#gap-1--bh-setup-check-is-an-undocumented-prerequisite),
still open) — until it's fixed in the tool itself, treat it as step 0 of every sequence below.

### 11. REQUIREMENT: your `bd` build must embed dolt >= 2.2.0

**This is the one to read if you run more than one host.** 0.7.0's multi-host model syncs bead
data with `bd dolt pull`. On a `bd` whose embedded dolt predates **v2.2.0**, that pull can hang
**indefinitely** on a large store — upstream [beads#4770](https://github.com/gastownhall/beads/issues/4770),
a quadratic `git cat-file` read. Measured here: 170s then killed, versus 3.2s on a fixed build.

**Updated advice (bh-zl3br):** use a released `bd` 1.3.x. The releases that embed the
pre-v2.2.0 Dolt transport code are listed in
[the 0.42.0 note](#bh-no-longer-advises-installing-bd-from-head-bh-zl3br). When this section was
written, the build with the fix was the release candidate v1.3.0-rc.1, and no stable release
then available could open a schema migrated from v62 through v66.

**Upgrading the standalone `dolt` CLI does not help.** dolt is statically compiled into `bd`
(a ~137 MB binary) and the CLI is never spawned. Verified by upgrading dolt 2.1.10 → 2.2.2 and
retesting: still hung.

Two escapes:

```sh
# 1. a released bd 1.3.x (the managed Nix path pins one). First install of the toolchain only:
#    if `nix profile list` already shows it, use `nix profile upgrade <name>` instead.
nix profile add github:beadhive/beadhive/latest#default

# 2. run bd against an external dolt sql-server (version: DOLT.md#supported-dolt-version)
bd init --server --server-host 127.0.0.1 --server-port <port>
```

The second is the more durable answer: `bd` issues fetch/pull as `CALL DOLT_FETCH(...)` over
the database connection, so the **server's** dolt does the transport work — which takes the
dolt version out of `bd`'s release cadence entirely. Verified at the dolt layer: dolt 2.2.2
fetched the same remote in **11 seconds** where an affected embedded build hung past 240s.

`bh setup check` now warns when it detects an affected `bd`. It is a **warning, not a gate** —
the hang needs a large store to bite, so a small or new hive may never hit it, and blocking
setup over a probabilistic issue would be worse than the issue.

### The upgrade, end to end

**Once, on every host**, after installing the new `bh` version:

```sh
bh setup check     # clears the post-install dependency gate (§10) — do this first, always
bh config init     # idempotent: never touches an existing config.yaml, mints host.yaml if absent
```

**Then, exactly one path per host** — pick based on whether this host is starting a fleet or
joining one that already exists.

**Path A — this host FOUNDS the fleet** (you have no `hq.remote` anywhere yet, and no other
host has stood one up):

```sh
bh hq init --create          # stand up HQ; --create makes a private empty remote if needed
bh config split               # reduce this host's config.yaml now that fleet.yaml is real (§3)
bh host provision --role executor --auto   # finishes registration; earlier steps
                                                    # (config init, hq clone) are already done
                                                    # and report `skipped`, not repeated
```

**Path B — this host JOINS a fleet another host already founded** (someone else's HQ):

```sh
bh config set hq.remote <owner>/<repo>   # the address its operator gave you; never guessed
bh host provision --role executor --auto   # or --role transient for an intermittently-used
                                          # laptop; no manual `bh config split` needed (§3) —
                                          # `hq clone`'s own reconciliation handles it and
                                          # reports what it dropped
```

Either path, finish by checking you actually landed usable: `bh host provision`'s own final
step is a verify gate, but you can re-run it any time — `bh doctor` also folds in a fleet-health
section.

### What's safe to delete, and what must never be copied

0.7.0 doesn't change the answer for most of `~/.beadhive/` — the full durable / regenerable /
machine-local / artifact classification for every entry already lives in
[beadhive-home-layout-contract.md](design/beadhive-home-layout-contract.md); don't re-derive it
by hand. The two facts from that contract worth repeating here, because they're exactly what
0.7.0 makes newly relevant:

- **`~/.beadhive/host.yaml` is machine-local, by design, forever.** Minted once, never
  regenerated, and explicitly never synced or templated. **Do not copy it to another host, put
  it in dotfiles sync, or restore it from another machine's backup** — doing so would make two
  hosts share one `host_id`, which breaks the fencing/identity model `guard_primary` and the
  per-host HQ manifest both key off. If a host is wiped and rebuilt, it gets a *new* `host.yaml`
  (and its old HQ manifest becomes exactly the kind of orphan `bh host remove` exists to clean
  up).
- **`~/.beadhive/hq-backups/` and `<hive>/.beads/backup/` are artifacts, not sources of truth.**
  Safe to prune with `bh backup reclaim` (§5); never the *only* copy of anything durable.
  `~/.beadhive/hq/` itself, by contrast, **is** durable — a fresh host obtains it via
  `bh hq clone`, never by hand-copying another host's directory.

## See also

- [DOLT.md](DOLT.md) — the store engine vs the optional central server, and how to tell which
  mode a hive is on.
- [design/dolt-server-mode-adr.md](design/dolt-server-mode-adr.md) — why shared server, why not
  embedded or bd's owned mode, and the migration/rollback path.
- [design/dolt-store-engine-liveness-adr.md](design/dolt-store-engine-liveness-adr.md) — what
  `bh` does when the store engine is down.
- [spikes/bh-00cq-external-dolt-sql-server.md](spikes/bh-00cq-external-dolt-sql-server.md) — the
  transport and latency measurements, with their method and caveats.
- [HQ.md](HQ.md) — Factory HQ in full: layout, naming, hub-vs-HQ, `push`/`status` mechanics.
- [CONFIGURATION.md — Fleet + host config](CONFIGURATION.md#fleet-host) — the full partition
  schema, `--scope fleet|host`, and `bh config split`'s exact behavior.
- [design/multi-host-model-adr.md](design/multi-host-model-adr.md) — the decision record for
  the host/lease/epoch model, including the amendment that split the lease from the fence.
- [design/backup-retention-boundary-adr.md](design/backup-retention-boundary-adr.md) — why
  three backup mechanisms exist and the retention policy behind each.
- [design/beadhive-home-layout-contract.md](design/beadhive-home-layout-contract.md) — every
  `~/.beadhive/` entry classified durable / regenerable / machine-local / artifact.
- [design/0.7.0-release-readiness.md](design/0.7.0-release-readiness.md) — the verified pass
  this guide's upgrade sequence is drawn from.
- [CHANGELOG.md](../CHANGELOG.md) — the mechanical, per-commit record.
