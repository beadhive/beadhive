# Adopt the release pointer on the factory and xeno-mac

Step-by-step instructions for the operator and the planner, for moving a host onto the release
pointer ([HOST-RUNTIME.md](../HOST-RUNTIME.md), [ADR](../design/host-runtime-release-pointer-adr.md))
and for the first upgrade, a rollback and the way back out. It covers two hosts:

| Host | OS and supervisor | Daemon unit | Account |
|---|---|---|---|
| factory | Linux, systemd **system** units | `beadhive-host.service` (the Frame Bridge is `beadhive-frame-bridge@factory`) | `bees` |
| xeno-mac | macOS, launchd | a per-user LaunchAgent, `dev.beadhive.bh-host-daemon-<hash>` | the operator's login |

Every command below, except the six read-only or verification commands listed in the
[last section](#where-each-command-was-exercised), was run end to end in the
[2026-12 rehearsal](release-pointer-rehearsal-2026-12.md) (a scratch `BH_HOME`, real platform
wheels, planted `systemctl`, `loginctl` and `sudo`) or is held by a test in
`tests/test_host_runtime_adopt.py`. That section maps each one. A step that was **not** exercised
says so on the spot.

This page is instructions for later. Writing it ran nothing against a real unit, a real
`~/.beadhive` or a real `~/.local/bin`.

**The factory is an enrolled frame.** From v0.49.7 a frame can adopt and switch again
(`bh-dvcc4f`); its procedure is [section 8](#8-the-factory-a-frame-from-v0497), rehearsed on a
scratch home with a fake catalog in the
[frame adoption rehearsal](frame-adoption-rehearsal-2026-12.md). Sections 3 and 5 are the
non-frame path (xeno-mac, or the factory only if `host.frame_id` were unset).

## Markers

- **[operator]** the operator must be present (a decision, a root password, a restart of a service
  that serves other people).
- **[root]** needs root. On the factory this means `sudo -n` (non-interactive: it refuses and never
  prompts), run by adopt and unadopt themselves. Only section 8 asks the operator for root by
  hand: the frame marker in the unit's config, if chosen (8.1), and the unit restart after a
  frame's manual switch or rollback (8.3).
- Unmarked steps run as the account that owns `$BH_HOME` (`bees` on the factory) and need no root.

Run every `bh host runtime ...` command as that account, on the host itself, with its `BH_HOME`
(the unit's `BH_HOME` on the factory: `/data/bees/beadhive`).

## Read this first: what blocks which host

| Constraint | Effect |
|---|---|
| **A frame adopts only a verified seal.** When `host.frame_id` is set, adopt refuses unless the release it adopts is sealed `artifact_verified: true`. With no `current` (the factory today), adopt stages the running version first and also requires the staged `measured_digest` to equal the digest the frame reports for the release it runs (v0.49.7, `bh-dvcc4f.6`). Up to v0.49.6 a frame with no `current` could not adopt at all. | On a frame, use [section 8](#8-the-factory-a-frame-from-v0497). |
| **`--allow-unverified-launcher` is refused on a frame.** | The escape hatch exists for non-frame hosts only. |
| **A frame switches only in a declared rollout.** On a frame, `bh-host-launch switch` and `rollback` exit 5 unless given `--rollout` (v0.49.7, `bh-dvcc4f.5`); `bh host runtime switch` and `rollback` never pass it. `bh host runtime rollout run` (ADR Decision 7) does not exist yet. | Until it does, a frame's upgrade is the manual `--rollout` path in [section 8.3](#83-a-later-switch-the-manual---rollout-path). |
| **Per-artifact catalog rows** (`hq_release_artifact`, ADR Decision 10, follow-up D14) are what lets a frame seal a release verified. A frame's `stage` refuses, retryably, until the release's rows are imported and readable. | Wait for HQ's catalog import of the release before staging on the factory. |

Whether either host is a frame depends on `host.frame_id` there; the preflight shows which.
If the preflight reports `frame true`, use section 8 instead of sections 3 and 5.

## 1. Preflight

All read-only.

1. **[operator] A quiet moment.** Adoption restarts the daemon once. On the factory the
   `try-restart` of `beadhive-host.service` also restarts the Frame Bridge
   (`Requires=beadhive-host.service`; ADR Decision 3). Pick a time when no dispatch, merge or
   validation is in flight and the operator is there to watch.
2. **Is this host a frame?**

   ```sh
   bh config get host.frame_id
   bh host runtime status
   ```

   `bh config get host.frame_id` is read-only and was **not exercised**.

   `status` prints `frame true` or `frame false (host.frame_id is not set)` once a pointer
   exists. Before adoption it prints `launcher: none (no launcher and no release to run it from)`.
   A frame: continue with [section 8](#8-the-factory-a-frame-from-v0497).
3. **Eligibility of the release.** On a frame, ask the grant before staging, and switch only on
   exit 0:

   ```sh
   bh host release-check <version>
   ```

   A non-frame host has no catalog and no grant, so this step does not apply there. (This verb was
   not run in the rehearsal; its exit codes are in `bh host release-check --help`: 0 admitted,
   1 refused, 2 usage, 3 undetermined.)
4. **Free space.** Stage refuses unless the free space under `releases/` is at least twice the
   size of the previous release (the one `current` names, else the newest sealed one). Check the
   filesystem that holds `$BH_HOME/releases`; each kept release is about one Python environment.
   A refusal names the shortfall and writes nothing.
5. **The daemon prerequisites.** `bh host ...` needs the setup check to pass (`bh setup check`),
   and the daemon needs `host.daemon.enabled` and a verifier file.
6. **Supervisor prerequisites, by host.** Adopt checks these before it writes anything and refuses
   with nothing left behind (`test_a_linger_refusal_comes_before_any_write`,
   `test_sudo_without_a_nopasswd_rule_refuses_before_any_write`).
   - **factory [root]:** non-interactive root must work for the account that runs adopt. Adopt
     itself runs `sudo -n true` first; if that fails it refuses before any write. The operator
     arranges the sudoers rule (`NOPASSWD`) beforehand. Adopt also refuses when the unit runs this
     `BH_HOME` as another account than the one running adopt, when the unit has no `User=` (so it
     is root), or when `beadhive-host.service` and its drop-ins do not let adopt tell which
     `BH_HOME` it runs (none set, a `%h` specifier, an unreadable `EnvironmentFile=`).
   - **xeno-mac:** the per-user launchd domain must be available.
7. **Record what exists now**, so you can compare after: `bh --version`, and on the factory the
   operator's own drop-ins (`10-bd-path.conf`, `20-hq-sql.conf`), which adopt keeps.

## 2. Stage the current release

Stage builds `releases/<version>` in place and seals it. It writes only under `releases/`: never
`switch.json`, `current`, `previous` or `launcher/`. It is a no-op for a version already sealed.

```sh
bh host runtime stage <version>
```

Use the version the host runs now (`bh --version`). From PyPI by default; pass
`--wheel <path-to-platform-wheel>` to install a local platform wheel instead. A pure wheel is
refused. A non-frame host warns `no release catalog on this host: ... (catalog_row null)` and
seals `artifact_verified: false`; that is expected.

Stage first, then adopt, or adopt first and stage the next release afterwards. For an upgrade
later, adopt must come **before** staging the target (see [section 5](#5-the-first-upgrade-stage-switch-and-confirm)).

## 3. Adopt

Adopt moves the daemon unit onto the launcher with an unconditional restart, links
`~/.local/bin/<name>` through `$BH_HOME/bin` to `current`, and records every change in
`adopt/adopt.json` before making it. It is idempotent: a second run repairs.

### xeno-mac (non-frame, LaunchAgent)

```sh
bh host runtime adopt
```

Without a verified seal it refuses and names the flag:

```text
adopt refused: the seal of <v> is artifact_verified: false (...); pass --allow-unverified-launcher to adopt it on this non-frame host
```

**[operator]** Passing the flag is the operator's decision: the launcher is then trusted on build
provenance alone, recorded in the seal as `allow_unverified_launcher: true`.

```sh
bh host runtime adopt --allow-unverified-launcher
```

Expected: `adopted release <v>: <LaunchAgent plist> now runs the launcher`, `current ->
releases/<v> (first pointer)`. The agent is rendered with `KeepAlive: true` and restarted once.
(The rehearsal used `systemd --user`; the LaunchAgent path is held by the `launchd` cases of
`test_adopt_then_unadopt_round_trips_units_and_links` and
`test_launchd_launcher_agent_keeps_alive_unconditionally`. Whether changing `ProgramArguments`
re-triggers macOS Background Task Management approval is **not known**; ADR, Migration, launchd.)

### factory (system unit [root])

If the preflight found `host.frame_id` set on the factory (it is an enrolled frame), use
[section 8](#8-the-factory-a-frame-from-v0497). The rest of this section is the non-frame path.

The factory daemon is the **system** unit `beadhive-host.service`. Adopt detects it by name in
`/etc/systemd/system` and drives it through one root drop-in; it does not write a per-user unit.

**[operator] [root]** Present for this step, because adopt restarts a system service.

```sh
bh host runtime adopt --allow-unverified-launcher
```

This is only possible while the host is **not** a frame (see the constraints above); on a frame
the command is refused with the catalog prerequisite. When it runs, adopt does, as `sudo -n`:

1. `sudo -n true`, before any write (refuses if root is not available non-interactively);
2. writes the drop-in `beadhive-host.service.d/90-bh-host-runtime.conf` (staged in
   `$BH_HOME/adopt/`, installed with `install -D -m 0644 -T`). It sets `BH_UNIT_BIN_DIR`, resets
   `ExecStart=` and sets it to `$BH_HOME/launcher/bh-host-launch`, and sets `Restart=always`;
3. `systemctl daemon-reload`;
4. `systemctl try-restart beadhive-host.service`. This is the one root step of the ADR's migration
   step 3: it restarts an active unit and leaves an inactive one alone. On the factory it restarts
   `beadhive-frame-bridge@factory` too (`Requires=`). That effect has **not** been tried on a real
   systemd manager.

The unit file itself is never written, and the operator's drop-ins (`10-bd-path.conf`,
`20-hq-sql.conf`) and the credentials and `ExecStartPre` stay. `adopt.json` records `unit.backend:
systemd-system`, `unit.system_unit: beadhive-host.service`, the drop-in path and `unit.created_dir`.
The Frame Bridge unit is not touched (ADR Decision 3): it stays on the uv tool environment.

If adopt stops half way, run the same command again; it finishes the job.

## 4. Verify

```sh
bh host runtime status
bh --version
bh host daemon status
bh hive ready
bh doctor
```

`bh hive ready` and `bh doctor` are read-only and were **not exercised**.

- `status` shows `current releases/<v>`, `previous absent`, `launcher installed`, `state settled`
  (or `in-progress` right after a switch), and `frame false` on a non-frame host.
- `~/.local/bin/bh --version` and `$BH_HOME/bin/bh --version` print the adopted version.
- `bh host daemon status` verifies the daemon's singleton and incarnation (not run in the
  rehearsal; see its `--help`).
- `bh hive ready` (`-v` for the breakdown) and `bh doctor` are read-only. `bh doctor` warns when
  the unit no longer runs the launcher, no longer restarts unconditionally, or (factory) the
  drop-in is missing; `adopt` repairs it (`test_doctor_flags_an_overwritten_unit_and_adopt_repairs_it`,
  `test_doctor_flags_a_missing_drop_in_and_adopt_repairs_it`). `bh doctor` is slow on the factory;
  run it in the background with no short timeout.
- Not proven on a real manager: the adopted unit starting, and restarting after exit 75.

## 5. The first upgrade: stage, switch and confirm

Not on a frame: until `bh host runtime rollout run` exists, a frame upgrades through the manual
`--rollout` path in [section 8.3](#83-a-later-switch-the-manual---rollout-path). On a non-frame
host:

1. **Stage the target, after adopt.** A release staged *before* adopt does not carry
   `allow_unverified_launcher`, so its confirm skips the launcher promotion (rehearsal, finding 4).

   ```sh
   bh host runtime stage <new-version>
   ```

2. **[operator] Switch.** The first window is the gate: the host config is frozen while a switch is
   unconfirmed.

   ```sh
   bh host runtime switch <new-version>
   bh host runtime status
   ```

   `switch <old> -> <new> is pending`; `status` shows `switch pending ...`. The launcher runs the
   new daemon as the supervisor restarts it. On a non-frame host no conformance job runs, so the
   gate never passes by itself and a switch holds at `gate_s` (600 s) for a manual confirm.
3. **Confirm**, once the new daemon is healthy (`bh host daemon status`, `bh doctor`):

   ```sh
   bh host runtime confirm
   ```

   `confirmed <old> -> <new>`; `previous` now names the old release. The launcher is promoted
   from the new release when its seal allows it. If it prints `launcher promotion skipped`, run:

   ```sh
   bh host runtime adopt --allow-unverified-launcher
   $BH_HOME/launcher/bh-host-launch reconcile
   ```

   `reconcile` prints `consistent (settled)` and the launcher is now the new release's.
4. **Prune** old releases when disk is short. `--dry-run` first:

   ```sh
   bh host runtime prune --dry-run
   bh host runtime prune
   ```

   `current` and `previous` are always kept; `runtime.json` `keep` (default 3) sets the rest.

## 6. Rollback

- **Automatic.** A health-gate failure (for example a conformance regression) rolls the switch back
  by itself: `switch.json` records `rolled-back` with the reason, `current` returns to the old
  release, the daemon exits 75 and the launcher ends. After the supervisor restarts it, the
  launcher runs the old release. The restart under a real systemd or launchd was not exercised.
- **By hand, before confirm** **[operator]**: roll an unconfirmed switch back to `from`.

  ```sh
  bh host runtime rollback
  ```

  (`--reason <kebab-case>` records a reason. This verb was not run in the rehearsal, which
  rolled back through the gate; it is the `bh-host-launch rollback` the gate itself runs.)
- **After confirm:** switch to the previous release with `bh host runtime switch <previous>` and
  confirm it as in section 5.
- **A bad launcher:** if the launcher itself cannot start, put the previous one back:

  ```sh
  bh host runtime launcher-restore
  bh host runtime status
  ```

  It writes only `launcher/`, and records the switch nonce so the bad launcher is not promoted
  again until the next confirm.

## 7. Unadopt and launcher-restore

Unadopt puts the pre-adopt install back **exactly**: the unit, then the links. It keeps `current`,
`releases/` and `launcher/`, so `adopt` re-adopts.

```sh
bh host runtime unadopt
```

- **xeno-mac:** restores the LaunchAgent from `adopt/units/`, restarts it, puts `~/.local/bin/*`
  back from their `.pre-adopt` names, removes `$BH_HOME/bin` if adopt created it, deletes `adopt/`.
- **factory [operator] [root]:** removes the drop-in (`sudo -n rm -f -- <drop-in>`), reloads,
  removes the drop-in directory when adopt created it and it is empty, restores the links, and only
  then `sudo -n systemctl try-restart beadhive-host.service` once, so the unit starts on its own
  `ExecStart` with the pre-adopt links in place. The unit's enablement is never changed.
- Unadopt depends on the pre-adopt install still existing: it refuses, naming them, when the
  restored unit's program, a restored link's target, a recorded unit backup, or (factory) the
  system unit is gone, and writes nothing. `--force` restores anyway; use it only on the
  operator's decision (`test_unadopt_refuses_when_the_pre_adopt_program_is_gone_unless_forced`,
  `test_unadopt_refuses_when_the_system_unit_is_gone_unless_forced`).
- A link or unit a human changed since adopt is left as it is and reported.
- After unadopt, run `bh --version` and `bh host daemon status`; `bh doctor` is quiet about the
  runtime when nothing is adopted.

`launcher-restore` is the way out when only the launcher is bad; `unadopt` is the way back to the
pre-adopt install.

## 8. The factory: a frame, from v0.49.7

The factory is an enrolled frame (`host.frame_id` is set in `~/.beadhive/config.yaml`) whose
daemon is the system unit `beadhive-host.service`, and it has no `current` yet. v0.49.7 carries
the three changes that let it adopt and switch again (`bh-dvcc4f`): a frame's first pointer from
a verified seal and `--rollout` in `bh-host-launch` (slice 1), adopt staging the running version
first and checking its seal and digest (slice 2), and the system unit adopted through the root
drop-in (slice 3). The steps below were rehearsed on a scratch home with a fake HQ catalog, a
planted system unit and planted `sudo`, in the
[frame adoption rehearsal](frame-adoption-rehearsal-2026-12.md); "(F6)" names its section 6. A
step marked **not exercised** was not run there.

### 8.1 Before adopting

1. **v0.49.7 is released and in HQ's catalog**: an active 0.49.7 manifest row and an active
   `x86_64-unknown-linux-gnu` wheel row whose sha256 matches the platform wheel. HQ imports a
   release from the Mac on a schedule (up to about an hour after the release). Ask the grant,
   and go on only on exit 0 (**not exercised**; the rehearsal's catalog was a fake):

   ```sh
   bh host release-check 0.49.7
   ```

   On any other exit, adopt nothing and install nothing:
   - **3 (undetermined)**: the catalog, authority or manifest could not be read. If the release
     is under an hour old, the import may not have run yet: wait and run it again. Otherwise stop
     and ask the operator.
   - **1 (refused)**: the frame's grant does not admit 0.49.7 (no active catalog row, or a pin
     or release policy that excludes it). Changing the grant or the catalog is HQ-side and the
     operator's: stop and ask. Do not work around it from the factory.

2. **Install v0.49.7 as the running `bh`** (the factory's usual install) and check that
   `bh --version` prints `0.49.7`. Adopt stages the running version, and refuses if the staged
   release's measured digest is not the one the frame reports for what it runs (F6, F7).
3. **[operator] Decide the frame marker for the unit.** The launcher and the daemon read
   `$BH_CONFIG` when it is set, else `$BH_HOME/config.yaml`. The unit sets
   `BH_CONFIG=/etc/beadhive/host-daemon/config.yaml`, which has no `host.frame_id`, while the
   operator's shell reads `~/.beadhive/config.yaml`, which has one. So the same `BH_HOME` is a
   frame for the operator and not a frame for the unit (F10). The decision is the operator's;
   the recommended default is to **leave it unset**, because that is how the daemon runs today.
   - **Leave it unset (recommended default).** Nothing in the daemon's config changes. The unit
     treats the host as not a frame for the release pointer: the launcher rolls back a
     crash-looping switch by itself and the gate can roll back a failing one. Switches from the
     operator's shell still need `--rollout` (8.3).
   - **Add `host.frame_id` to `/etc/beadhive/host-daemon/config.yaml`** ([root]). This changes
     the **daemon's frame identity**, not only the gate and the launcher. The daemon reads that
     file for everything it does, and every frame check keys on `host.frame_id` in it:
     `host.frame_binding()` / `frame_enrolled()` (`src/beadhive/host.py`), the hive lease's
     `_frame_plane` (`host_lease.py`), the eligibility decision (`frame_eligibility.py`,
     `decision_for`) and the daemon's own `_is_frame` (`host_daemon.py`). With the marker, the
     daemon's lease, authority and eligibility code treats the host as an enrolled frame and
     takes the protected path, where it can refuse outright: `AUTHORITY_NOT_READY: SQL frame has
     no local host identity` or `enrolled frame has no local host identity` when there is no
     `host.yaml` under the unit's `BH_HOME`, `AUTHORITY_NOT_READY: SQL frame binding absent`, or
     `AUTHORITY_NOT_READY: SQL control-plane binding unavailable`. For the release pointer, the
     health gate then holds every switch at `gate_s` for a manual confirm (its beat leg stays
     inconclusive until `bh-nnh6f9`), its rollback is refused and only holds, and the launcher's
     crash-loop rollback is refused and it keeps running `current` (F8). A bad release waits for
     the operator's `rollback --rollout`.

     **Prove the edited config before the unit restarts.** Make the change in a copy, check it
     as the unit would read it, and only then install it over the real file. Run as `bees`, with
     the unit's `BH_HOME`:

     ```sh
     cand=/data/bees/beadhive/frame-marker-candidate.yaml
     install -m 0600 /etc/beadhive/host-daemon/config.yaml "$cand"
     bh config get host.frame_id   # the id to add, from the operator's config
     # add  host: { frame_id: <that id> }  to "$cand" by hand, keeping every other key
     BH_HOME=/data/bees/beadhive BH_CONFIG="$cand" bh config validate
     BH_HOME=/data/bees/beadhive BH_CONFIG="$cand" bh host eligible
     BH_HOME=/data/bees/beadhive BH_CONFIG="$cand" bh host list --lease-hive <a hive this host serves>
     ```

     `config validate` must exit 0. `host eligible` runs the same `decision_for` as the daemon
     and must show the frame eligible, not `authority_available` false. `host list
     --lease-hive` reads that hive's lease through `_frame_plane` and must print a LEASE column,
     not one of the refusals above. All three are read-only. If any fails, stop, keep the unit's
     config as it is and ask the operator. Only when all pass ([root]):

     ```sh
     sudo cp -p /etc/beadhive/host-daemon/config.yaml /etc/beadhive/host-daemon/config.yaml.pre-frame-marker
     sudo install -o root -g bees -m 0640 -T "$cand" /etc/beadhive/host-daemon/config.yaml
     rm "$cand"
     ```

     Do this before the restart that adopt (8.2) or step 4 of 8.3 does, so the daemon never
     starts on an unproven config. `root:bees 0640` is what the file has on the factory today;
     to undo, put `config.yaml.pre-frame-marker` back the same way and restart the unit. None of
     this proof was **exercised**: the rehearsal only flipped the marker on a scratch home (F10).
4. **The rest of the preflight** ([section 1](#1-preflight)) applies: a quiet moment (adopt
   restarts the unit, and with it the Frame Bridge; 8.2 step 2 takes the frame out of
   service), free space under `releases/`, the daemon's prerequisites, and `sudo -n` for
   `bees`.

### 8.2 Stage and adopt

1. **Stage, and read the seal:**

   ```sh
   bh host runtime stage 0.49.7
   jq '{artifact_verified, measured_digest}' /data/bees/beadhive/releases/0.49.7/.bh-release
   ```

   `artifact_verified` must be `true` (F6). On a frame, a missing or unreadable artifact row
   refuses with nothing staged (`... a frame does not seal an unverified release it could verify
   later: retry once the per-artifact rows are imported and readable`): wait and run it again. A
   sha256 that differs from the row, or a manifest row that is not active, refuses for good: stop
   and ask (F5). The `jq` read was **not exercised**.
2. **[operator] Take the frame out of service.** Adopt restarts the daemon unit, and the Frame
   Bridge with it (it `Requires=` the daemon), so treat it like a switch: `bh host cordon`, then
   `bh host drain` (wait for `drained`), then `bh host park`; each is
   `bh host <verb> plan|apply|check <frame-id>` (see `bh host <verb> --help`), as in 8.3 step 2.
   **Not exercised**: these talk to HQ.
3. **[operator] [root] Adopt, with no flag:**

   ```sh
   bh host runtime adopt
   ```

   On a frame with no `current` it stages 0.49.7 (a no-op now), checks that the staged seal says
   `artifact_verified: true` and that its `measured_digest` equals the running release's, then
   makes the first pointer by running `releases/0.49.7/bin/bh` as `bh-host-launch switch 0.49.7`
   (`current -> releases/0.49.7`, no `switch.json`). It installs `launcher/bh-host-launch` from
   that release, links `~/.local/bin/*` through `/data/bees/beadhive/bin`, and drives the system
   unit as in [section 3](#factory-system-unit-root): `sudo -n true`, the drop-in
   `beadhive-host.service.d/90-bh-host-runtime.conf` (`ExecStart=` reset to
   `/data/bees/beadhive/launcher/bh-host-launch`, `Restart=always`, `BH_UNIT_BIN_DIR`),
   `daemon-reload` and one `try-restart`. No user unit is written (F6). Its first line:

   ```text
   adopted release 0.49.7: /etc/systemd/system/beadhive-host.service.d/90-bh-host-runtime.conf now runs the launcher
   ```

   It refuses, before `current` exists, when the staged seal is not verified, when the digests
   differ (`... adopting it would change the frame's identity. Stage the release the frame runs,
   or install the staged one, then adopt again`), and when given `--allow-unverified-launcher`
   (F7). The rehearsal called adopt from Python; the line above is the CLI's rendering of the
   same result (`host_cli.py`), followed by adopt's notes.
4. **Verify**, as in [section 4](#4-verify), and:

   ```sh
   bh host runtime status
   systemctl show beadhive-host.service -p ExecStart -p DropInPaths -p Restart
   ```

   `status` shows `frame true`, `current releases/0.49.7`, `previous absent`,
   `switch none recorded` and `launcher installed` (F6). The unit shows the launcher as
   `ExecStart`, `90-bh-host-runtime.conf` last in `DropInPaths` and `Restart=always`; that read
   of a real manager was **not exercised**.
5. **[operator] Back in service**: `bh host resume`, then `bh host eligible` must show the frame
   eligible on 0.49.7. If it does not, leave the frame parked and ask the operator; the way back
   is 8.4. **Not exercised**: these talk to HQ.

### 8.3 A later switch: the manual `--rollout` path

Until `bh host runtime rollout run` exists (slice 4, deferred), every switch after adoption is
done by hand as below. `--rollout` declares the caller a rollout; it is not an authority (the
launcher reads local files only) and it never admits a first pointer from an unverified seal
(F7). `switch` and `rollback` take it; every other subcommand refuses it as a usage error,
exit 2. `bh host runtime switch` and `rollback` do not pass it and keep exiting 5 on a frame, by
design (F8).

1. **Release-check and stage the target** `<v>`, and read its seal, as in 8.1 step 1 and 8.2
   step 1.
2. **[operator] Take the frame out of service.** `bh host cordon`, then `bh host drain` (wait for
   `drained`), then `bh host park`; each is `bh host <verb> plan|apply|check <frame-id>` (see
   `bh host <verb> --help`). **Not exercised**: these talk to HQ.
3. **[operator] Switch**, with the launcher, as `bees`:

   ```sh
   BH_HOME=/data/bees/beadhive /data/bees/beadhive/launcher/bh-host-launch switch <v> --rollout
   bh host runtime status
   ```

   `switch <old> -> <v> is pending`, and `current` names `<v>` (F8). Without `--rollout` it
   exits 5 and changes nothing.
4. **[operator] [root] Restart the daemon unit** so the launcher starts `<v>`'s daemon as attempt
   1 (this restarts the Frame Bridge too):

   ```sh
   sudo systemctl try-restart beadhive-host.service
   ```

   **Not exercised** on a real manager; the rehearsal ran the launcher by hand.
5. **The health gate.** With the frame marker in the unit's config (8.1 step 3), the daemon's
   gate holds the switch at `gate_s` (600 s by default): `status` shows
   `switch held <old> -> <v>, reason gate-timeout` (F8). With it unset (the recommended
   default), the gate also holds a healthy switch for a manual confirm, since no conformance job
   runs (as in [section 5](#5-the-first-upgrade-stage-switch-and-confirm)), but it can roll a
   failing one back by itself: read `status` before step 6. Check the new daemon with
   `bh host daemon status` and `bh doctor` (slow; run it in the background).
6. **[operator] Confirm or roll back.**
   - Healthy:

     ```sh
     bh host runtime confirm
     ```

     `confirmed <old> -> <v>`; `previous` names `<old>`, and the launcher is promoted from
     `<v>`'s `bin/bh` because its seal is verified (F8).
   - Not healthy:

     ```sh
     BH_HOME=/data/bees/beadhive /data/bees/beadhive/launcher/bh-host-launch rollback --rollout --reason operator-rollback
     ```

     `rolled back <v> -> <old> (operator-rollback)` and `current` names `<old>` again (F8). It
     runs `<old>`'s `bh config validate` first; an exit 1 from it refuses and holds the switch
     (`rollback-refused`), anything else inconclusive rolls back with a warning. Then restart the
     unit as in step 4, so `<old>` runs.
7. **[operator] Back in service**: `bh host resume`, then `bh host eligible` must show the frame
   eligible on `<v>` (or `<old>` after a rollback). **Not exercised**: these talk to HQ.

While a switch is unconfirmed on a frame, a crash-looping `<v>` is **not** rolled back by the
launcher (with the frame marker in the unit's config): it logs `no rollback: this host holds a
frame grant ...; running current` and keeps running `<v>` (F8). Roll it back by hand as in step 6.

### 8.4 The way back

`bh host runtime unadopt` as in [section 7](#7-unadopt-and-launcher-restore) (**[operator]
[root]** on the factory). It keeps `current`, `releases/` and `launcher/`. Unadopt on a frame was
**not exercised** in the frame rehearsal.

## The first real adoption: the factory, 2026-12-21

The factory adopted its first pointer on 2026-12-21 at 23:14 PST, on release 0.54.5, as a real
(not rehearsed) run. What it printed and what was read back afterwards:

- `bh host runtime adopt` printed `adopted release 0.54.5 ... current -> releases/0.54.5 (first
  pointer); launcher/bh-host-launch installed from 0.54.5's bin/bh; the system unit
  beadhive-host.service runs the launcher through
  /etc/systemd/system/beadhive-host.service.d/90-bh-host-runtime.conf`.
- `bh host runtime status`: frame `true`, current `releases/0.54.5`, previous absent, switch
  none recorded, launcher installed.
- `systemctl`: `ExecStart=/home/bees/.beadhive/launcher/bh-host-launch`, `Restart=always`, and the
  `DropInPaths` end with `90-bh-host-runtime.conf`.
- The links resolve as `~/.local/bin/bh` to `~/.beadhive/bin/bh` to `releases/0.54.5/bin/bh`.
- `bh host eligible`: all nine predicates pass.

What differed from the plan: the frame marker was left unset in
`/etc/beadhive/host-daemon/config.yaml`, and the cordon was skipped because the factory lacks the
authority writer. The root step came through `/etc/sudoers.d/bh-host-runtime`; its wildcard is a
follow-up (`bh-1n9mrb`). After adopt no step needs sudo: the next upgrade is `stage`, `switch`,
`confirm`.

## What remains unproven

- A real systemd manager restarting (`Restart=always` after exit 75) and stopping the adopted
  unit **through a switch**, and a real launchd doing the same. The factory's real adoption
  (2026-12-21) showed the unit configured to run the launcher, but no switch has run on it yet;
  the rehearsal and tests used planted `systemctl`, `loginctl` and `sudo`.
- The effect of `Requires=beadhive-host.service` on the Frame Bridge when `try-restart` runs; the
  Frame Bridge also keeps using the uv tool environment, with its `uv tool install --force` race.
- Staging or adopting on an enrolled frame with a **real** HQ catalog: the frame rehearsal used a
  fake catalog, so `bh host release-check` and the imported per-artifact rows were not exercised.
- A frame's manual rollout around the switch: `bh host cordon`, `drain`, `park`, `resume` and
  `eligible`, and the unit restart that starts the switched release under a real systemd.
- Whether a changed LaunchAgent re-triggers macOS Background Task Management approval.
- `bh host release-check`, `bh host runtime rollback` by hand, `bh host daemon status`, `bh hive
  ready` and `bh doctor` after adoption were not part of the rehearsal; they are read-only or
  documented in HOST-RUNTIME.md and their help.

## Where each command was exercised

Rehearsal sections are in [release-pointer-rehearsal-2026-12.md](release-pointer-rehearsal-2026-12.md);
"frame rehearsal" sections are in [frame-adoption-rehearsal-2026-12.md](frame-adoption-rehearsal-2026-12.md).
Tests are in `tests/test_host_runtime_adopt.py`; the ones that run the real launcher need
`BH_HOST_LAUNCH_BIN`.

| Runbook command | Exercised in |
|---|---|
| `bh host runtime status` (before adopt, after switch, after rollback) | rehearsal 3, 5, 6, 8; `bh-host-launch status` section 8 |
| `bh host runtime stage <v> [--wheel W]` | rehearsal 3 |
| `bh host runtime adopt` (refused without the flag) | rehearsal 4 |
| `bh host runtime adopt --allow-unverified-launcher` (first, repair) | rehearsal 4, 5; `test_adopt_then_unadopt_round_trips_units_and_links` |
| adopt of a system unit: `sudo -n true`, drop-in install, `daemon-reload`, `try-restart` | `test_a_system_unit_is_adopted_through_one_root_drop_in_and_unadopted_exactly`, `test_planted_sudo_and_systemctl_end_to_end`, `test_cli_adopt_and_unadopt_a_system_unit` |
| system-unit refusals (no `sudo -n`, ambiguous `BH_HOME`, other account) | `test_sudo_without_a_nopasswd_rule_refuses_before_any_write`, `test_an_ambiguous_system_unit_refuses_before_any_write`, `test_the_shipped_system_unit_is_recognised_when_it_runs_this_home` |
| system-unit repair, drop-in directory cleanup, doctor warning | `test_a_system_unit_repair_reloads_and_restarts_once_more`, `test_a_drop_in_directory_adopt_created_is_removed_again`, `test_doctor_flags_a_missing_drop_in_and_adopt_repairs_it` |
| adopt of a LaunchAgent (`KeepAlive: true`) | `test_launchd_launcher_agent_keeps_alive_unconditionally`, `test_launchd_repair_reloads_an_unchanged_agent`; the `launchd` case of `test_adopt_then_unadopt_round_trips_units_and_links` |
| adopt refused on a frame; `switch` exit 5 (v0.49.6 and earlier) | rehearsal 10; frame rehearsal 5 |
| frame: `stage` verified, and refused for a missing, wrong, revoked or unreadable row | frame rehearsal 5, 6 |
| frame: `bh host runtime adopt` with no `current` (first pointer, system-unit drop-in) | frame rehearsal 6; `test_a_frame_adopts_its_first_pointer_from_a_verified_seal_through_the_real_launcher`, `test_a_frame_with_no_current_adopts_a_verified_seal_with_the_running_digest` |
| frame: adopt refusals (unverified seal, digest mismatch, the flag) | frame rehearsal 7; `test_a_frame_with_no_current_stages_then_refuses_an_unverified_seal`, `test_a_frame_with_no_current_refuses_a_digest_mismatch_before_the_switch`, `test_the_real_launcher_refuses_a_frame_first_pointer_from_an_unverified_seal`, `test_cli_adopt_on_a_frame_exits_1_with_the_prerequisite` |
| frame: `bh-host-launch switch <v> --rollout`, `rollback --rollout`; exit 5 without it; exit 2 elsewhere | frame rehearsal 8; `test_rollout_is_wired_end_to_end_through_the_real_launcher_on_a_frame` |
| frame: the gate's hold, `bh host runtime confirm`, launcher promotion | frame rehearsal 8; `test_rollout_is_wired_end_to_end_through_the_real_launcher_on_a_frame` |
| frame: the launcher's crash-loop rollback refused | frame rehearsal 8; `test_the_real_launcher_start_mode_never_declares_a_rollout` |
| factory (real, 2026-12-21): `bh host runtime adopt` (first pointer, system-unit drop-in), `bh host runtime status`, `systemctl show` of `ExecStart`, `Restart` and `DropInPaths`, the `~/.local/bin/bh` link chain, `bh host eligible` (nine predicates) | the factory adoption above; `cordon` skipped (no authority writer) |
| frame: `bh host release-check`, `cordon`, `drain`, `park`, `resume`, `jq` on the seal, `systemctl show` and `try-restart` after a switch, unadopt | **not exercised** |
| linger refusal before any write | `test_a_linger_refusal_comes_before_any_write` (rehearsal 11 found the old behavior) |
| `bh host runtime switch <v>` | rehearsal 5, 6 |
| `bh host runtime confirm` | rehearsal 5 |
| repair adopt, then `$BH_HOME/launcher/bh-host-launch reconcile` | rehearsal 5 |
| `stage`, `switch`, `confirm` on an adopted host | `test_real_stage_switch_confirm_on_an_adopted_host` |
| automatic rollback by the gate | rehearsal 6 |
| `bh host runtime prune [--dry-run]` | rehearsal 7 |
| `bh host runtime launcher-restore` | rehearsal 8 |
| `bh host runtime unadopt` | rehearsal 9, 11; `test_adopt_then_unadopt_round_trips_units_and_links`, `test_unadopt_leaves_a_link_a_human_changed` |
| `bh host runtime unadopt --force` (guarded) | `test_cli_unadopt_force_flag`, `test_unadopt_refuses_when_the_pre_adopt_program_is_gone_unless_forced`, `test_unadopt_refuses_when_the_system_unit_is_gone_unless_forced` |
| `bh --version` after adopt and after unadopt | rehearsal 4, 9 |
| `bh config set host.frame_id` / `unset` (frame probe) | rehearsal 10 |
| `bh config get host.frame_id`, `bh host release-check`, `bh host runtime rollback`, `bh host daemon status`, `bh hive ready`, `bh doctor` | **not exercised**; flags checked against `--help` and HOST-RUNTIME.md; `bh doctor`'s unit checks by the `test_doctor_*` tests above |
