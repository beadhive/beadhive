# Frame adoption rehearsal, 2026-12

Bead `bh-dvcc4f.8` (epic `bh-dvcc4f`). The 11-step rehearsal plan of the spike
[`bh-xhyo7o`](../spikes/bh-xhyo7o-frame-adoption.md) ("Rehearsal plan"), run end to end on a
**scratch** `BH_HOME` with a fake HQ catalog, a planted system unit, planted `sudo` and planted
daemons. It used the code of the three slices that make up the fix, all on the bead branch
(container `wt/bead/epic/bh-dvcc4f` at `b7a7f1d1b`):

- slice 1, `bh-dvcc4f.5`: the native first pointer on a frame from a verified seal, and
  `--rollout` on `bh-host-launch switch` and `rollback`;
- slice 2, `bh-dvcc4f.6`: on a frame with no `current`, adopt stages the running version first,
  then checks the staged seal and its measured digest;
- slice 3, `bh-dvcc4f.7`: a frame whose daemon is a system unit adopts through the root drop-in,
  never a user unit.

Slice 4 (`bh host runtime rollout run`) is deferred and was not built; section 9 says what stands
in for it. The factory procedure that follows from this rehearsal is in
[adopt-release-pointer.md](adopt-release-pointer.md), section 8.

Nothing real was written. Sections 1 and 11 fingerprint the real `~/.beadhive`, the
`~/.local/bin` links, the user and system units and the running daemons, read-only, and the two
fingerprints are identical.

## How it ran

A driver script in the scratch root (not committed) ran every step as Python calls into
`beadhive` plus real `bh-host-launch` subprocesses, under `env -i` with `HOME`, `BH_HOME`,
`TMPDIR` and every `XDG_*` directory inside the scratch root (asserted before any step), and
`BH_CONFIG` and `WS_CONFIG` unset. `PATH` starts with planted `systemctl`, `sudo`, `loginctl` and
`launchctl` that log and exit 97; none was ever invoked (the planted log does not exist at the
end). Adopt's unit backends get injected fakes, so no step reaches a systemd manager or root.

The native checks are also kept as tests, in `tests/test_host_runtime_adopt.py` (section "a
frame, the real launcher"). They need a built `bh` and are skipped without one:

```sh
CARGO_TARGET_DIR=<scratch>/target cargo build --locked -p beadhive --bin bh
BH_HOST_LAUNCH_BIN=<scratch>/target/debug/bh uv run pytest tests/test_host_runtime_adopt.py -k real
```

```text
PASSED tests/test_host_runtime_adopt.py::test_a_frame_adopts_its_first_pointer_from_a_verified_seal_through_the_real_launcher
PASSED tests/test_host_runtime_adopt.py::test_the_real_launcher_refuses_a_frame_first_pointer_from_an_unverified_seal[False]
PASSED tests/test_host_runtime_adopt.py::test_the_real_launcher_refuses_a_frame_first_pointer_from_an_unverified_seal[True]
PASSED tests/test_host_runtime_adopt.py::test_rollout_is_wired_end_to_end_through_the_real_launcher_on_a_frame
PASSED tests/test_host_runtime_adopt.py::test_the_real_launcher_start_mode_never_declares_a_rollout
PASSED tests/test_host_runtime_adopt.py::test_round_trip_with_the_real_first_pointer[systemd]
PASSED tests/test_host_runtime_adopt.py::test_round_trip_with_the_real_first_pointer[launchd]
PASSED tests/test_host_runtime_adopt.py::test_real_stage_switch_confirm_on_an_adopted_host[False]
PASSED tests/test_host_runtime_adopt.py::test_real_stage_switch_confirm_on_an_adopted_host[True]
9 passed, 145 deselected in 6.68s
```

## Outcome

| Step | What | Result | Section |
|---|---|---|---|
| 1 | Snapshot the real host | taken, read-only | 1 |
| 2 | Build the candidate binary | `cargo build` into a scratch target dir, through the light lane | 2 |
| 3 | Scratch environment | `env -i`, scratch homes, planted tools first on `PATH` | 3 |
| 4 | Fake wheels and catalog | variant ok plus variants (a) to (d) | 4 |
| 5 | Baseline on v0.49.6 | adopt refuses with nothing staged; a verified seal still gets exit 5 from `switch`; variants (a) to (d) refuse with nothing left | 5 |
| 6 | Candidate adoption | first pointer from a verified seal, no flag, no `switch.json`; one root drop-in on the system unit; no user unit | 6 |
| 7 | Candidate negatives | an unverified seal is refused by adopt and by `switch`, with and without `--rollout`; `--allow-unverified-launcher` is refused; a digest mismatch is refused before the switch | 7 |
| 8 | Later switch | without `--rollout`: exit 5 (`switch`, the Python wrapper, `rollback`); `--rollout` is a usage error on every other subcommand; `switch --rollout` goes `pending`; the launcher's start mode still refuses its crash-loop rollback; the gate holds at `gate_s`; `confirm` promotes the launcher; `rollback --rollout` rolls back | 8 |
| 9 | `rollout run` | not built (slice 4 deferred); the manual `--rollout` path stands in | 9 |
| 10 | Frame verdict by config | `frame true` with `$BH_HOME/config.yaml`, `frame false` with a `BH_CONFIG` that has no `frame_id` | 10 |
| 11 | Tear down and verify | scratch homes removed; the real host fingerprint is unchanged | 11 |

## Findings

1. **Slices 1 to 3 together let a frame adopt and switch again.** On v0.49.6 the factory is
   deadlocked (section 5: no `current`, so adopt refuses, and `switch` refuses even a verified
   first pointer). With the slices, adopt on a frame with no `current` stages the running
   release, checks its seal and digest, makes the first pointer through the real
   `bh-host-launch switch`, installs the launcher and writes one root drop-in (section 6). A
   later switch goes through `bh-host-launch switch <v> --rollout` (section 8).
2. **The slice 1 review's two items hold, through the real binary.** (a) `--rollout` is taken by
   `switch` and `rollback` only; `confirm`, `hold`, `ready`, `prune`, `status` and `reconcile`
   exit 2 with "does not take --rollout"; without it a frame still exits 5, through
   `bh host runtime switch` too. (b) The launcher's start mode never declares a rollout: with
   `max_failures: 1` and a crashing daemon, its crash-loop rollback is refused on the frame, the
   record stays `pending` and the launcher runs `current`. Both are now tests (above).
   **Gap:** their natural home is the binary-level suite `crates/beadhive/tests/runtime.rs`, which
   this bead had no grant to edit. The Python tests need `BH_HOST_LAUNCH_BIN` and are skipped by
   `bh work check`, which does not build the binary for the Python suite.
3. **Gap (native, cosmetic):** on a frame the launcher logs `rolling back <to> -> <from>
   (crash-loop); running <from>'s bh config validate first` and then refuses before any check
   runs (`rollback_inner` checks the frame before the config check). The line promises a check
   that does not happen. Rewording it is a `crates/` change (`launch.rs`), not made here.
4. **The frame marker depends on the config the launcher reads (E4.5, section 10).** On the
   factory, `~/.beadhive/config.yaml` sets `host.frame_id` but the unit's
   `BH_CONFIG=/etc/beadhive/host-daemon/config.yaml` does not. So the operator's shell is a frame,
   while the launcher and daemon started by the unit are not: there the launcher's crash-loop
   rollback and the gate's rollback are **not** refused. This is the operator's config decision
   before adopting (runbook, section 8).
5. **Rehearsal artifact, not a defect:** the rollback's `from` check exited 70 (section 8). The
   scratch releases are labelled 0.49.7 to 0.49.9 but their `bin/bh` is the branch's crate
   (0.49.6), so the shim refuses to run a payload of another version. Exit 70 is inconclusive and
   the rollback proceeded with a warning, as specified. On the factory each release's `bin/bh`
   matches its payload.

Not proven here: a real HQ catalog (`bh host release-check`, the imported per-artifact rows), a
real systemd manager restarting the unit through the drop-in, the HQ verbs `bh host cordon`,
`drain`, `park`, `resume` and `eligible`, the gate running inside a real daemon (it was driven
directly, with an injected wall clock), and the Frame Bridge restart that `Requires=` implies.

## Transcript

`$SCRATCH` is the rehearsal root, `/home/bees/scratch-builds/bh-dvcc4f-8`. `$TREE` is the bead
worktree. Lines starting `>>>` are Python calls the driver made; lines starting `$` are
subprocesses. Every `- ok:` line is an assertion that held; the driver stops at the first one that
does not.

### 1. The real host before

`driver/snapshot.sh`: entry names and types under `~/.beadhive` (hashed, since the running
daemon updates several mtimes), the mtime of its `config.yaml`, the presence of each
release-pointer entry, the names and mtimes of `releases/`, the `~/.local/bin` links, user unit
files, `systemctl show` properties of `beadhive-host.service` and the Frame Bridge, and the
unit's file and drop-in mtimes. It reads names, mtimes and properties only; no file contents and
no environment values. Taken at 2026-12-16T10:04Z, after the build in section 2 (which writes
only the scratch target directory) and before any rehearsal step.

```text
~/.beadhive -> /data/bees/beadhive: 76 entries, names+types sha256 54a6abe0bf4fdc4d
~/.beadhive/config.yaml mtime 2026-11-27 01:43:36.417903956 +0000
~/.beadhive/current absent
~/.beadhive/previous absent
~/.beadhive/switch.json absent
~/.beadhive/switch.lock absent
~/.beadhive/launcher absent
~/.beadhive/runtime.json absent
~/.beadhive/adopt absent
~/.beadhive/bin absent
~/.beadhive/releases: a69b3755ed8b306a (names+mtimes sha256), 8 entries
~/.local/bin/bh -> ~/.local/share/uv/tools/beadhive/bin/bh
~/.local/bin/bh-mcp -> ~/.local/share/uv/tools/beadhive/bin/bh-mcp
~/.local/bin/bh-host-daemon -> ~/.local/share/uv/tools/beadhive/bin/bh-host-daemon
~/.local/bin/beadlog -> ~/.local/share/uv/tools/beadhive/bin/beadlog
~/.local/bin/beadhive-frame-bridge -> ~/.local/share/uv/tools/beadhive/bin/beadhive-frame-bridge
systemd --user unit files beadhive*: 0
systemd --user unit files bh-host-daemon*: 0
beadhive-host.service:
  ActiveEnterTimestamp=Wed 2026-12-16 08:58:10 UTC
  ActiveState=active
  DropInPaths=/etc/systemd/system/beadhive-host.service.d/10-bd-path.conf /etc/systemd/system/beadhive-host.service.d/20-hq-sql.conf
  ExecStart={ path=/home/bees/.local/bin/bh-host-daemon ; argv[]=/home/bees/.local/bin/bh-host-daemon
  FragmentPath=/etc/systemd/system/beadhive-host.service
  MainPID=2545337
  NRestarts=0
  Restart=on-failure
/etc/systemd/system/beadhive-host.service{,.d/*} mtimes:
  /etc/systemd/system/beadhive-host.service 2026-09-22T19:21:41.7881979020
  /etc/systemd/system/beadhive-host.service.d 2026-10-14T05:03:41.9773880040
  /etc/systemd/system/beadhive-host.service.d/10-bd-path.conf 2026-09-19T19:02:23.4853907010
  /etc/systemd/system/beadhive-host.service.d/20-hq-sql.conf 2026-10-14T05:03:41.9773880040
beadhive-frame-bridge@factory.service:
  ActiveEnterTimestamp=Wed 2026-12-16 08:58:10 UTC
  ActiveState=active
  MainPID=2545350
  NRestarts=0
```

### 2. The candidate binary

Built from the bead branch (no `crates/` change on it beyond the container's slice 1), into a
scratch target directory, through the single-slot light lane:

```console
$ light-lane env CARGO_TARGET_DIR=$SCRATCH/target cargo build --locked -j 8 -p beadhive --bin bh
   Compiling beadhive v0.49.6 ($TREE/crates/beadhive)
    Finished `dev` profile [unoptimized + debuginfo] target(s) in 9.62s
$ sha256sum $SCRATCH/target/debug/bh
95ec121d8f6d876bd692990bea5b0307a8aae6e43fb6332a1247d32ca5789eb9  $SCRATCH/target/debug/bh
```

For the baseline (section 5), the installed v0.49.6 `bh` was copied into the scratch root
(`cb01885821d3694b...`) and `src/` was taken with `git archive v0.49.6 src`. Each binary runs as
`bh-host-launch` through a symlink of that name (the program picks its mode by its own name).

### 3. The scratch environment

- `env -i` with `HOME=$SCRATCH/run/user`, `BH_HOME=$SCRATCH/run/home`,
  `XDG_CONFIG_HOME=$SCRATCH/run/xdg` (and the other `XDG_*` under `$SCRATCH/run`),
  `TMPDIR=$SCRATCH/tmp`, `PATH=$SCRATCH/planted:/usr/bin:/bin`; `BH_CONFIG` and `WS_CONFIG`
  unset. The driver asserts all of it before its first step.
- `$BH_HOME/config.yaml` is the planted marker `host:\n  frame_id: rehearsal-frame\n` and nothing
  else. `$BH_HOME/releases/beadhive-0.28.4/` mirrors the factory's legacy entries (E4.2).
- `~/.local/bin/{bh,bh-mcp,bh-host-daemon,beadlog,beadhive-frame-bridge}` link to planted
  scripts in `$SCRATCH/run/uv-tool/bin`, like the uv tool environment.
- `$SCRATCH/run/etc-systemd-system/beadhive-host.service` has the factory's shape: `User=`,
  `Environment=BH_HOME=$BH_HOME`, `ExecStart=~/.local/bin/bh-host-daemon`,
  `Restart=on-failure`, and two planted operator drop-ins, `10-bd-path.conf` and
  `20-hq-sql.conf` (dummy values).
- Adopt's seams: the real `_launch` (it runs `releases/<v>/bin/bh` as `bh-host-launch`), the real
  stage with the fake catalog, a recording user-manager fake that answers linger `yes`, and a
  planted `sudo -n` that runs `install`, `rm` and `rmdir` only on paths it asserts are under
  `$SCRATCH`, and records `systemctl` calls without running them.

### 4. Fake wheels and the fake catalog

- `make_wheel` (from `tests/test_host_runtime_stage.py`) builds a platform wheel per version,
  tag `manylinux_2_34_x86_64` (Rust target `x86_64-unknown-linux-gnu`).
- The installer is the tests' `FakeInstaller`, then `bin/bh` is the candidate binary plus a
  per-version tail (so a launcher promotion is visible by its bytes), and `bin/bh-host-daemon` is
  a planted script that logs which release ran it and exits 3 (a crashing daemon).
- Variant **ok**: an active manifest row carrying the wheel's measured digest, and an active
  per-artifact `x86_64-unknown-linux-gnu` wheel row whose sha256 matches the wheel
  (`wheels_read: true`). Variants: **(a)** no artifact row, **(b)** a wrong sha256, **(c)** a
  revoked manifest row, **(d)** the artifact rows could not be read. **none**: no catalog at all.
- The digest the frame reports for its running release is measured the way the heartbeat
  measures it (`measure_distribution`), over a separate install of the same wheel outside
  `$BH_HOME`. The mismatch case installs a wheel of the same version with a different payload.

### 5. Baseline: the deadlock on today's code (v0.49.6)

The Python side is `git archive v0.49.6 src`; the native side is the installed 0.49.6 `bh`, copied
into the scratch tree and run as `bh-host-launch` (both read only scratch files here).

**adopt on a frame with no `current`** (E1.2):

```console
>>> adopt(seams(frame=True, running_version='0.49.7'))
  AdoptRefused: this host is a frame: a frame adopts the launcher only from a release sealed artifact_verified: true, and that needs per-artifact catalog rows (hq_release_artifact: version, target, kind, sha256; host runtime ADR Decision 10, follow-up D14) with a row matching this host's wheel and an active manifest row, checked by bh host runtime stage; --allow-unverified-launcher is for non-frame hosts only
```

- ok: adopt refuses on a frame with no current
- ok: nothing was staged (the refusal comes before staging)

**stage with the fake catalog, variant ok**:

```console
>>> stage('0.49.7')  # on a frame, fake catalog variant ok
  staged: artifact_verified true, measured_digest 2261cdc74d1ec870..., allow_unverified_launcher absent
```

- ok: 0.49.7 stages on the frame
- ok: the seal says artifact_verified: true

**the native first pointer from that verified seal** (E1.4):

```console
$ $SCRATCH/run-baseline/tools/v0.49.6/bh-host-launch switch 0.49.7
  bh-host-launch switch: this host holds a frame grant (host.frame_id is set): a frame switches through the parked rollout flow (`bh host runtime rollout run`), not by hand
  [exit 5]
```

- ok: the 0.49.6 bh-host-launch refuses the frame's first pointer (exit 5)
- ok: no current was made

```console
>>> adopt(seams(frame=True, running_version='0.49.7'))
  AdoptRefused: this host is a frame: a frame adopts the launcher only from a release sealed artifact_verified: true, and that needs per-artifact catalog rows (hq_release_artifact: version, target, kind, sha256; host runtime ADR Decision 10, follow-up D14) with a row matching this host's wheel and an active manifest row, checked by bh host runtime stage; --allow-unverified-launcher is for non-frame hosts only
```

- ok: adopt still refuses (no current, so no seal to check)

**stage variants (a) to (d) on a frame** (E2.1, E2.3):

```console
>>> stage('0.49.8')  # on a frame, fake catalog variant a-no-row
  StageRefused: the catalog holds no row for the x86_64-unknown-linux-gnu wheel of 0.49.8; a frame does not seal an unverified release it could verify later: retry once the per-artifact rows are imported and readable
```

- ok: variant a-no-row refuses
- ok: nothing of 0.49.8 is left in releases/

```console
>>> stage('0.49.8')  # on a frame, fake catalog variant b-wrong-sha
  StageRefused: catalog digest mismatch: beadhive-0.49.8-py3-none-manylinux_2_34_x86_64.whl has sha256 1d3c2db6cd7236724462692c4e5642be36f2103dafd4f8605a46fe7184cbebc6, the x86_64-unknown-linux-gnu artifact row holds 0000000000000000000000000000000000000000000000000000000000000000
```

- ok: variant b-wrong-sha refuses
- ok: nothing of 0.49.8 is left in releases/

```console
>>> stage('0.49.8')  # on a frame, fake catalog variant c-revoked
  StageRefused: the manifest row of this release is revoked, not active
```

- ok: variant c-revoked refuses
- ok: nothing of 0.49.8 is left in releases/

```console
>>> stage('0.49.8')  # on a frame, fake catalog variant d-unreadable
  StageRefused: the catalog could not be read for the x86_64-unknown-linux-gnu wheel of 0.49.8; a frame does not seal an unverified release it could verify later: retry once the per-artifact rows are imported and readable
```

- ok: variant d-unreadable refuses
- ok: nothing of 0.49.8 is left in releases/

### 6. Candidate adoption: the first pointer from a verified seal, system unit

A frame (`host.frame_id: rehearsal-frame`) with no `current`, running 0.49.7; its daemon is the
planted system unit `beadhive-host.service` (User=, BH_HOME, `~/.local/bin/bh-host-daemon`,
`Restart=on-failure`, drop-ins 10 and 20). The fake catalog answers variant ok. The frame's reported
digest is measured from a separate install of the same wheel (the uv tool environment's stand-in).

```console
>>> adopt(seams(frame=True, running_version='0.49.7'))
  adopted: release 0.49.7, unit $SCRATCH/run/etc-systemd-system/beadhive-host.service.d/90-bh-host-runtime.conf
  note: current -> releases/0.49.7 (first pointer)
  note: launcher/bh-host-launch installed from 0.49.7's bin/bh
  note: the system unit beadhive-host.service runs the launcher through $SCRATCH/run/etc-systemd-system/beadhive-host.service.d/90-bh-host-runtime.conf
```

- ok: adopt succeeds on the frame with no current and no flag
- ok: adopt staged the running version 0.49.7 first
- ok: the staged seal says artifact_verified: true
- ok: the seal carries no allow_unverified_launcher
- ok: the staged measured digest equals the frame's reported digest
- ok: current -> releases/0.49.7
- ok: the first pointer wrote no switch.json
- ok: no previous
- ok: launcher/bh-host-launch is 0.49.7's bin/bh (installed by adopt)

System-unit path (slice 3):

```console
$ cat $SCRATCH/run/etc-systemd-system/beadhive-host.service.d/90-bh-host-runtime.conf
  # bh host runtime adopt: this unit runs the release-pointer launcher.
  # bh host runtime unadopt removes this file; bh host runtime adopt repairs it.
  [Service]
  Environment="BH_UNIT_BIN_DIR=$SCRATCH/run/home/bin"
  ExecStart=
  ExecStart=$SCRATCH/run/home/launcher/bh-host-launch
  Restart=always
```

- ok: one root drop-in 90-bh-host-runtime.conf was installed
- ok: it resets ExecStart to the launcher
- ok: it sets Restart=always
- ok: the unit file itself is unchanged
- ok: the operator's drop-ins are kept
- ok: no per-user unit was written ($XDG_CONFIG_HOME/systemd/user empty)
- ok: no systemctl --user call

```console
fake sudo calls:
  sudo -n true
  sudo -n install -D -m 0644 -T $SCRATCH/run/home/adopt/.90-bh-host-runtime.conf.q_uu1jo_ $SCRATCH/run/etc-systemd-system/beadhive-host.service.d/90-bh-host-runtime.conf
  sudo -n systemctl daemon-reload
  sudo -n systemctl try-restart beadhive-host.service
```

- ok: every root step went through sudo -n
- ok: daemon-reload then one try-restart of the system unit
- ok: ~/.local/bin/bh -> $BH_HOME/bin/bh
- ok: ~/.local/bin/bh-mcp -> $BH_HOME/bin/bh-mcp
- ok: ~/.local/bin/bh-host-daemon -> $BH_HOME/bin/bh-host-daemon

```console
$ $SCRATCH/run/home/launcher/bh-host-launch status
  home      $SCRATCH/run/home
  frame     true (host.frame_id is set (rehearsal-frame))
  current   releases/0.49.7
  previous  absent
  switch    none recorded
  state     no-record
  launcher  installed
  releases
    0.49.7  (current)
  [exit 0]
```

### 7. Candidate negative cases

Each case runs in its own scratch home, a copy of the legacy shape.

**7a. A seal staged unverified, then adopted on a frame** (staged as a non-frame host with no
catalog):

```console
>>> BH_HOME=$SCRATCH/run/home-unverified stage('0.49.7')  # on a non-frame host, fake catalog variant none
  note: warning: no release catalog on this host: the staged payload is not verified against one (catalog_row null)
  staged: artifact_verified false, measured_digest 2261cdc74d1ec870..., allow_unverified_launcher absent
```

- ok: sealed artifact_verified: false

```console
>>> BH_HOME=$SCRATCH/run/home-unverified adopt(seams(frame=True, running_version='0.49.7'))
  AdoptRefused: this host is a frame and the staged seal of 0.49.7 is not artifact_verified: true: a frame adopts the launcher only from a release sealed artifact_verified: true, and that needs per-artifact catalog rows (hq_release_artifact: version, target, kind, sha256; host runtime ADR Decision 10, follow-up D14) with a row matching this host's wheel and an active manifest row, checked by bh host runtime stage; --allow-unverified-launcher is for non-frame hosts only
```

- ok: adopt on the frame refuses the unverified seal
- ok: no current

**7b. `--allow-unverified-launcher` on a frame:**

```console
>>> BH_HOME=$SCRATCH/run/home-unverified adopt(seams(frame=True, running_version='0.49.7'), allow_unverified_launcher=True)
  AdoptRefused: this host is a frame: a frame adopts the launcher only from a release sealed artifact_verified: true, and that needs per-artifact catalog rows (hq_release_artifact: version, target, kind, sha256; host runtime ADR Decision 10, follow-up D14) with a row matching this host's wheel and an active manifest row, checked by bh host runtime stage; --allow-unverified-launcher is for non-frame hosts only
```

- ok: refused before anything

**7c. The native first pointer from the unverified seal, with and without `--rollout`:**

```console
$ BH_HOME=$SCRATCH/run/home-unverified $SCRATCH/run/tools/candidate/bh-host-launch switch 0.49.7
  bh-host-launch switch: this host holds a frame grant (host.frame_id is set): a frame's release pointer moves only in a declared rollout (`bh-host-launch switch <v> --rollout` or `bh-host-launch rollback --rollout`, run by the operator with the host parked), not by hand. Its first pointer needs a release sealed artifact_verified: true, with or without --rollout, and releases/0.49.7 does not qualify: its seal says artifact_verified: false
  [exit 5]
```

- ok: exit 5 without --rollout

```console
$ BH_HOME=$SCRATCH/run/home-unverified $SCRATCH/run/tools/candidate/bh-host-launch switch 0.49.7 --rollout
  bh-host-launch switch: this host holds a frame grant (host.frame_id is set): a frame's release pointer moves only in a declared rollout (`bh-host-launch switch <v> --rollout` or `bh-host-launch rollback --rollout`, run by the operator with the host parked), not by hand. Its first pointer needs a release sealed artifact_verified: true, with or without --rollout, and releases/0.49.7 does not qualify: its seal says artifact_verified: false
  [exit 5]
```

- ok: exit 5 with --rollout too: the flag never admits an unverified first pointer
- ok: still no current

**7d. A verified seal whose measured digest differs from the frame's reported digest:**

(the frame reports sha256:15e018946ac245d9..., a different build of 0.49.7)

```console
>>> BH_HOME=$SCRATCH/run/home-digest adopt(seams(frame=True, running_version='0.49.7'))
  AdoptRefused: this host is a frame and the staged release 0.49.7's measured digest (2261cdc74d1ec8707d860812b91a2e1d83518d102983f0b0ddd1fec1eee9895d) is not the digest the frame reports for the running release (15e018946ac245d95d6c3b1c6d2b5f2520e0afcdf07ca0450bb7bf716b25f6bd); adopting it would change the frame's identity. Stage the release the frame runs, or install the staged one, then adopt again
```

- ok: adopt refuses the digest mismatch
- ok: the staged seal was verified
- ok: no current: refused before the switch
- ok: no launcher installed

### 8. A later switch with `--rollout`, the health-gate hold, confirm, rollback

**Stage 0.49.8** (variant ok) and try every way to switch without `--rollout`:

```console
>>> stage('0.49.8')  # on a frame, fake catalog variant ok
  staged: artifact_verified true, measured_digest 2261cdc74d1ec870..., allow_unverified_launcher absent
```

```console
$ $SCRATCH/run/home/launcher/bh-host-launch switch 0.49.8
  bh-host-launch switch: this host holds a frame grant (host.frame_id is set): a frame's release pointer moves only in a declared rollout (`bh-host-launch switch <v> --rollout` or `bh-host-launch rollback --rollout`, run by the operator with the host parked), not by hand
  [exit 5]
```

- ok: bh-host-launch switch without --rollout exits 5 on a frame

```console
$ bh host runtime switch 0.49.8   # host_runtime_verbs.delegate, the verb's body
  bh-host-launch switch: this host holds a frame grant (host.frame_id is set): a frame's release pointer moves only in a declared rollout (`bh-host-launch switch <v> --rollout` or `bh-host-launch rollback --rollout`, run by the operator with the host parked), not by hand
  [exit 5]
```

- ok: the Python wrapper (no --rollout) exits 5 too

```console
$ $SCRATCH/run/home/launcher/bh-host-launch rollback
  bh-host-launch rollback: this host holds a frame grant (host.frame_id is set): a frame's release pointer moves only in a declared rollout (`bh-host-launch switch <v> --rollout` or `bh-host-launch rollback --rollout`, run by the operator with the host parked), not by hand
  [exit 5]
```

- ok: rollback without --rollout exits 5

**(a) `--rollout` through the real binary: only switch and rollback take it:**

```console
$ $SCRATCH/run/home/launcher/bh-host-launch confirm --rollout
  bh-host-launch: confirm does not take --rollout
    (usage text omitted)
  [exit 2]
```

- ok: confirm --rollout is a usage error (exit 2)

```console
$ $SCRATCH/run/home/launcher/bh-host-launch hold --rollout
  bh-host-launch: hold does not take --rollout
    (usage text omitted)
  [exit 2]
```

- ok: hold --rollout is a usage error (exit 2)

```console
$ $SCRATCH/run/home/launcher/bh-host-launch status --rollout
  bh-host-launch: status does not take --rollout
    (usage text omitted)
  [exit 2]
```

- ok: status --rollout is a usage error (exit 2)

```console
$ $SCRATCH/run/home/launcher/bh-host-launch reconcile --rollout
  bh-host-launch: reconcile does not take --rollout
    (usage text omitted)
  [exit 2]
```

- ok: reconcile --rollout is a usage error (exit 2)

```console
$ $SCRATCH/run/home/launcher/bh-host-launch prune --rollout
  bh-host-launch: prune does not take --rollout
    (usage text omitted)
  [exit 2]
```

- ok: prune --rollout is a usage error (exit 2)

```console
$ $SCRATCH/run/home/launcher/bh-host-launch ready ready --nonce n --attempt 1 --rollout
  bh-host-launch: ready does not take --rollout
    (usage text omitted)
  [exit 2]
```

- ok: ready --rollout is a usage error (exit 2)
- ok: nothing moved

**The manual rollout switch to 0.49.8:**

```console
$ $SCRATCH/run/home/launcher/bh-host-launch switch 0.49.8 --rollout
  switch 0.49.7 -> 0.49.8 is pending
  [exit 0]
```

- ok: switch --rollout exits 0
- ok: switch.json: pending 0.49.7 -> 0.49.8
- ok: current -> releases/0.49.8

**(b) The launcher's start mode never declares a rollout:** in a copy of this home with
`runtime.json` `max_failures: 1`, start the launcher (no subcommand). The planted daemon exits 3,
which reaches `max_failures`; the crash-loop rollback is refused on the frame and the launcher runs
`current` instead.

```console
$ BH_HOME=$SCRATCH/run/home-crashloop $SCRATCH/run/home-crashloop/launcher/bh-host-launch
  bh-host-launch: attempt 1 ended unplanned (crash-loop, Exited(3)): failure 1 of 1
  bh-host-launch: rolling back 0.49.8 -> 0.49.7 (crash-loop); running 0.49.7's bh config validate first
  bh-host-launch: no rollback: this host holds a frame grant (host.frame_id is set): a frame's release pointer moves only in a declared rollout (`bh-host-launch switch <v> --rollout` or `bh-host-launch rollback --rollout`, run by the operator with the host parked), not by hand; running current
  [exit 3]
```

```console
$ cat $SCRATCH/run/daemon.log
  daemon of 0.49.8 ran (attempt nonce dceb454b92547f3377b594cc4b1bd03a)
  daemon of 0.49.8 ran (attempt nonce none)
```

- ok: the launcher logged the refused rollback and ran current
- ok: switch.json is still pending (failures 1), not rolled-back
- ok: current is still releases/0.49.8
- ok: 0.49.8's daemon ran twice: attempt 1, then current after the refusal

**The health gate on a frame holds the switch** (the real `GateRunner` with a frame's beat leg,
`no_in_daemon_beat`, and an injected wall clock; its writes are the real `bh-host-launch hold`):

```console
>>> GateRunner(detect(BH_HOME), beat=no_in_daemon_beat, wall=fake).tick()
  look 1 at started_at+1s: wait (no conformance run of 0.49.8 yet; no in-daemon beat yet (bh-nnh6f9): the gate holds on a frame)
  look 2 at started_at+gate_s: hold, gate-timeout (gate_s (600s) elapsed: no conformance run of 0.49.8 yet; no in-daemon beat yet (bh-nnh6f9): the gate holds on a frame)
  bh-host-launch calls by the gate: [('hold', '--reason', 'gate-timeout', '--nonce', 'dceb454b92547f3377b594cc4b1bd03a', '--state', 'pending')]
```

- ok: before gate_s the gate waits and writes nothing (the frame's beat leg is inconclusive)
- ok: at gate_s the gate holds
- ok: switch.json: held, gate-timeout

```console
$ $SCRATCH/run/home/launcher/bh-host-launch status
  home      $SCRATCH/run/home
  frame     true (host.frame_id is set (rehearsal-frame))
  current   releases/0.49.8
  previous  absent
  switch    held 0.49.7 -> 0.49.8, reason gate-timeout (nonce dceb454b92547f3377b594cc4b1bd03a, attempt 0, failures 0)
  held      for 0s since 2026-12-16T10:12:16Z (held_max 3600s)
  state     in-progress
  launcher  installed
  releases
    0.49.7
    0.49.8  (current)
  [exit 0]
```

**The operator confirms** (`bh host runtime confirm`, which passes no `--rollout`; confirm has no
frame check):

```console
$ bh host runtime confirm   # host_runtime_verbs.delegate
  confirmed 0.49.7 -> 0.49.8
  [exit 0]
```

- ok: confirm exits 0
- ok: switch.json: confirmed
- ok: previous -> releases/0.49.7
- ok: the launcher was promoted from 0.49.8's bin/bh (verified seal on a frame)

**Stage 0.49.9, switch with `--rollout`, then roll back with `--rollout`:**

```console
>>> stage('0.49.9')  # on a frame, fake catalog variant ok
  staged: artifact_verified true, measured_digest 2261cdc74d1ec870..., allow_unverified_launcher absent
```

```console
$ $SCRATCH/run/home/launcher/bh-host-launch switch 0.49.9 --rollout
  switch 0.49.8 -> 0.49.9 is pending
  [exit 0]
```

- ok: pending 0.49.8 -> 0.49.9

```console
$ $SCRATCH/run/home/launcher/bh-host-launch rollback --rollout --reason operator-rollback
  rolled back 0.49.9 -> 0.49.8 (operator-rollback)
    warning: `from` could not be checked: `bh config validate` exited 70; rolling back anyway
  bh: refusing to run the Python payload: package version mismatch (exit 70)
    shim:        beadhive 0.49.6 (this `bh`, $SCRATCH/run/home/releases/0.49.8/bin/bh)
    payload:     beadhive 0.49.8, whose RECORD in $SCRATCH/run/home/releases/0.49.8/lib/python3.12/site-packages lists this `bh`
    environment: $SCRATCH/run/home/releases/0.49.8
    repair:      reinstall beadhive==0.49.6 into that environment (`uv tool install --reinstall beadhive==0.49.6`)
  [exit 0]
```

- ok: rollback --rollout exits 0
- ok: switch.json: rolled-back, operator-rollback
- ok: current is back at releases/0.49.8

**A frame with `switch.json` but no `current`** (a copy of this home with `current` removed):

```console
$ BH_HOME=$SCRATCH/run/home-no-current $SCRATCH/run/home/launcher/bh-host-launch switch 0.49.9
  bh-host-launch switch: this host holds a frame grant (host.frame_id is set): a frame's release pointer moves only in a declared rollout (`bh-host-launch switch <v> --rollout` or `bh-host-launch rollback --rollout`, run by the operator with the host parked), not by hand
  [exit 5]
```

- ok: switch without --rollout exits 5 (not the first-pointer row)
- ok: no current was made

### 9. `bh host runtime rollout run` (slice 4)

`bh host runtime --help` lists: status, switch, confirm, rollback, prune, stage, launcher-restore,
adopt, unadopt

- ok: there is no rollout verb: slice 4 is deferred, not built here

The manual path in section 8 (`bh-host-launch switch <v> --rollout`, the gate's hold, `bh host
runtime confirm` or `bh-host-launch rollback --rollout`) is what the factory runs until it lands.
`bh host cordon`, `drain`, `park`, `resume` and `eligible` talk to HQ and were not run.

### 10. The frame verdict depends on which config the launcher reads (E4.5)

```console
$ $SCRATCH/run/home/launcher/bh-host-launch status --json
  {"home":"$SCRATCH/run/home","frame":true,"current":{"release":"0.49.8"},"previous":{"release":"0.49.7"},"record":{"format":1,"nonce":"71f2afdd7fbe748ccb0980b298351b75","from":"0.49.8","to":"0.49.9","started_at":"2026-12-16T10:12:16Z","gate_s":600,"attempt":{"n":0,"ready":null},"failures":0,"state":"rolled-back","reason":"operator-rollback"},"record_status":"ok","unconfirmed":false,"reconcile":{"row":"settled","needs_repair":false,"inconsistent":false,"detail":""},"releases":[{"version":"0.49.7","sealed":true,"artifact_verified":true,"current":false,"previous":true},{"version":"0.49.8","sealed":true,"artifact_verified":true,"current":true,"previous":false},{"version":"0.49.9","sealed":true,"artifact_verified":true,"current":false,"previous":false}],"launcher":{"present":true,"previous_present":true,"promoted":"dceb454b92547f3377b594cc4b1bd03a"},"crash_loop":{"history":"absent","crash_looping":false,"quick_exits":0,"last_exec":null,"backoff_until":null},"held":null,"runtime":{"keep":3,"gate_s":600,"ready_timeout_s":120,"max_failures":3,"held_max":3600,"frame_evidence":{"in_process":false},"rollout":{"pull":false,"max_unavailable":1},"launcher":{"poll_s":1,"stop_grace_s":10,"backoff_s":2,"backoff_max_s":300,"burst_window_s":60,"burst_threshold":3,"burst_backoff_s":2,"burst_backoff_max_s":300},"warnings":[]},"frame_check":{"config":"$SCRATCH/run/home/config.yaml","why":"host.frame_id is set (rehearsal-frame)"}}
  [exit 0]
```

```console
$ BH_CONFIG=$SCRATCH/run/daemon-config.yaml $SCRATCH/run/home/launcher/bh-host-launch status --json
  {"home":"$SCRATCH/run/home","frame":false,"current":{"release":"0.49.8"},"previous":{"release":"0.49.7"},"record":{"format":1,"nonce":"71f2afdd7fbe748ccb0980b298351b75","from":"0.49.8","to":"0.49.9","started_at":"2026-12-16T10:12:16Z","gate_s":600,"attempt":{"n":0,"ready":null},"failures":0,"state":"rolled-back","reason":"operator-rollback"},"record_status":"ok","unconfirmed":false,"reconcile":{"row":"settled","needs_repair":false,"inconsistent":false,"detail":""},"releases":[{"version":"0.49.7","sealed":true,"artifact_verified":true,"current":false,"previous":true},{"version":"0.49.8","sealed":true,"artifact_verified":true,"current":true,"previous":false},{"version":"0.49.9","sealed":true,"artifact_verified":true,"current":false,"previous":false}],"launcher":{"present":true,"previous_present":true,"promoted":"dceb454b92547f3377b594cc4b1bd03a"},"crash_loop":{"history":"absent","crash_looping":false,"quick_exits":0,"last_exec":null,"backoff_until":null},"held":null,"runtime":{"keep":3,"gate_s":600,"ready_timeout_s":120,"max_failures":3,"held_max":3600,"frame_evidence":{"in_process":false},"rollout":{"pull":false,"max_unavailable":1},"launcher":{"poll_s":1,"stop_grace_s":10,"backoff_s":2,"backoff_max_s":300,"burst_window_s":60,"burst_threshold":3,"burst_backoff_s":2,"burst_backoff_max_s":300},"warnings":[]},"frame_check":{"config":"$SCRATCH/run/daemon-config.yaml","why":"host.frame_id is not set"}}
  [exit 0]
```

- ok: with $BH_HOME/config.yaml (frame_id set): frame true
- ok: with BH_CONFIG naming a config without frame_id: frame false

### Fence check

- ok: no planted systemctl, sudo or loginctl was invoked

### 11. Tear down and verify

The scratch homes were removed by explicit path, the gated tests above were run once more, and the
fingerprint was taken again at 2026-12-16T10:13Z:

```console
$ rm -rf -- $SCRATCH/run $SCRATCH/run-baseline $SCRATCH/baseline $SCRATCH/pytest $SCRATCH/tmp
$ ls $SCRATCH/planted.log
ls: cannot access '$SCRATCH/planted.log': No such file or directory
$ driver/snapshot.sh > snapshot-after.txt; diff snapshot-before.txt snapshot-after.txt && echo IDENTICAL
IDENTICAL
```

```text
~/.beadhive -> /data/bees/beadhive: 76 entries, names+types sha256 54a6abe0bf4fdc4d
~/.beadhive/config.yaml mtime 2026-11-27 01:43:36.417903956 +0000
~/.beadhive/current absent
~/.beadhive/previous absent
~/.beadhive/switch.json absent
~/.beadhive/switch.lock absent
~/.beadhive/launcher absent
~/.beadhive/runtime.json absent
~/.beadhive/adopt absent
~/.beadhive/bin absent
~/.beadhive/releases: a69b3755ed8b306a (names+mtimes sha256), 8 entries
~/.local/bin/bh -> ~/.local/share/uv/tools/beadhive/bin/bh
~/.local/bin/bh-mcp -> ~/.local/share/uv/tools/beadhive/bin/bh-mcp
~/.local/bin/bh-host-daemon -> ~/.local/share/uv/tools/beadhive/bin/bh-host-daemon
~/.local/bin/beadlog -> ~/.local/share/uv/tools/beadhive/bin/beadlog
~/.local/bin/beadhive-frame-bridge -> ~/.local/share/uv/tools/beadhive/bin/beadhive-frame-bridge
systemd --user unit files beadhive*: 0
systemd --user unit files bh-host-daemon*: 0
beadhive-host.service:
  ActiveEnterTimestamp=Wed 2026-12-16 08:58:10 UTC
  ActiveState=active
  DropInPaths=/etc/systemd/system/beadhive-host.service.d/10-bd-path.conf /etc/systemd/system/beadhive-host.service.d/20-hq-sql.conf
  ExecStart={ path=/home/bees/.local/bin/bh-host-daemon ; argv[]=/home/bees/.local/bin/bh-host-daemon
  FragmentPath=/etc/systemd/system/beadhive-host.service
  MainPID=2545337
  NRestarts=0
  Restart=on-failure
/etc/systemd/system/beadhive-host.service{,.d/*} mtimes:
  /etc/systemd/system/beadhive-host.service 2026-09-22T19:21:41.7881979020
  /etc/systemd/system/beadhive-host.service.d 2026-10-14T05:03:41.9773880040
  /etc/systemd/system/beadhive-host.service.d/10-bd-path.conf 2026-09-19T19:02:23.4853907010
  /etc/systemd/system/beadhive-host.service.d/20-hq-sql.conf 2026-10-14T05:03:41.9773880040
beadhive-frame-bridge@factory.service:
  ActiveEnterTimestamp=Wed 2026-12-16 08:58:10 UTC
  ActiveState=active
  MainPID=2545350
  NRestarts=0
```

The real `~/.beadhive` still has no `current`, `previous`, `switch.json`, `launcher`,
`runtime.json`, `adopt` or `bin`; its entry list, `config.yaml` and `releases/` are unchanged;
there are still no user units; `beadhive-host.service` keeps the same `ExecStart`, drop-ins,
`MainPID` and `NRestarts=0`, and so does the Frame Bridge. The scratch target directory and the
driver stay under `$SCRATCH` as a build cache; neither is a home.
