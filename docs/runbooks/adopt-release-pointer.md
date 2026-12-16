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

## Markers

- **[operator]** the operator must be present (a decision, a root password, a restart of a service
  that serves other people).
- **[root]** needs root. On the factory this means `sudo -n` (non-interactive: it refuses and never
  prompts), run by adopt and unadopt themselves. Nothing here asks you to type `sudo`.
- Unmarked steps run as the account that owns `$BH_HOME` (`bees` on the factory) and need no root.

Run every `bh host runtime ...` command as that account, on the host itself, with its `BH_HOME`
(the unit's `BH_HOME` on the factory: `/data/bees/beadhive`).

## Read this first: what blocks which host

| Constraint | Effect |
|---|---|
| **A frame refuses an unverified seal.** When `host.frame_id` is set, adopt refuses unless `current`'s seal says `artifact_verified: true`. The platform wheel is unverified today, because the catalog holds only the pure wheel's digest. | Check whether the factory is a frame (preflight step 2). If `host.frame_id` is set, adopt **cannot run yet**. If it is unset, this row does not apply. |
| **`--allow-unverified-launcher` is refused on a frame.** | The escape hatch exists for non-frame hosts only. |
| **A frame cannot `switch` by hand.** `bh-host-launch switch` exits 5 and points at `bh host runtime rollout run`, which does not exist yet (ADR Decision 7). | A frame's upgrade goes through the rollout flow, not this runbook's switch step. |
| **Per-artifact catalog rows** (`hq_release_artifact`, ADR Decision 10, follow-up D14) are what lets a frame adopt. | Until they exist, the factory sections of this runbook are the prepared procedure, to run only once the preflight says it will not refuse. |

Whether either host is a frame depends on `host.frame_id` there; the preflight shows which.
If the preflight reports `frame true` on either host, stop at preflight: adopt will refuse.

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
   A frame: stop here (see the table above).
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

If the preflight found `host.frame_id` set on the factory, stop: adopt refuses there. The rest of
this section applies only when it is unset.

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

Not on a frame: a frame upgrades through the rollout flow, which does not exist yet. On a
non-frame host:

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

## What remains unproven

- A real systemd manager starting, restarting (`Restart=always` after exit 75) and stopping the
  adopted unit, and a real launchd doing the same; the rehearsal and tests used planted
  `systemctl`, `loginctl` and `sudo`.
- The effect of `Requires=beadhive-host.service` on the Frame Bridge when `try-restart` runs; the
  Frame Bridge also keeps using the uv tool environment, with its `uv tool install --force` race.
- Staging or adopting on an enrolled frame with a real HQ catalog (a frame refuses today, ADR
  Decision 10).
- Whether a changed LaunchAgent re-triggers macOS Background Task Management approval.
- `bh host release-check`, `bh host runtime rollback` by hand, `bh host daemon status`, `bh hive
  ready` and `bh doctor` after adoption were not part of the rehearsal; they are read-only or
  documented in HOST-RUNTIME.md and their help.

## Where each command was exercised

Rehearsal sections are in [release-pointer-rehearsal-2026-12.md](release-pointer-rehearsal-2026-12.md).
Tests are in `tests/test_host_runtime_adopt.py`.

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
| adopt refused on a frame; `switch` exit 5 | rehearsal 10; `test_a_frame_refuses_naming_the_catalog_prerequisite`, `test_cli_adopt_on_a_frame_exits_1_with_the_prerequisite` |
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
