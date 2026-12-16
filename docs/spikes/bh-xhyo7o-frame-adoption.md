# Spike `bh-xhyo7o` — what an enrolled frame needs to adopt and switch the release pointer

**Bead:** `bh-xhyo7o` · **Seat:** `dev/framespike` · **Type:** research-only (no product code)
**Feeds decision on:** `bh-dvcc4f` (fix(host): release-pointer adoption on an enrolled frame, the
factory: verified seal and rollout path, plus drop-in override safety)

## Question

The factory is an enrolled frame (`host.frame_id` = `beadhive-factory`). On it, `bh host runtime
adopt` refuses with the "unverified seal" prerequisite, and `bh-host-launch switch` exits 5,
pointing at `bh host runtime rollout run`, which does not exist. The question: **what is the
smallest change that lets the factory adopt 0.49.6 and later switch to a newer release, and does
it touch `crates/`?** That breaks down into five parts:

1. Why does adopt refuse on a frame?
2. How does a seal become `artifact_verified: true`, and is it checked against the HQ release
   catalog?
3. What does `bh-host-launch switch` expect from `bh host runtime rollout run`?
4. What is the smallest change, and does it need `crates/` (and so a grant)?
5. How can it be rehearsed on a scratch `BH_HOME` with a fake catalog?

This spike does **not** ask about the HQ rollout record (ADR D11), the frame-side `rollout.pull`
(D12), the in-daemon beat (`bh-nnh6f9`), the factory Frame Bridge, Nix frames, or a fleet of more
than one frame.

## Method

- Read `src/beadhive/host_runtime_adopt.py`, `host_runtime_stage.py`, `host_runtime_reader.py`,
  `host_runtime_gate.py`, `host_release_check.py`, `host_daemon.py`, `daemon_platform.py`,
  `daemon_supervisor.py` and `host_cli.py`. Read `crates/beadhive/src/runtime/` (`store.rs`,
  `cli.rs`, `frame.rs`, `launch.rs`, `record.rs`, `tests.rs`) and the binary-level tests in
  `crates/beadhive/tests/` (`runtime.rs`) **read-only**. Also read
  `src/beadhive/host_runtime_verbs.py`, `src/beadhive/release_measurement.py`,
  `docs/HOST-RUNTIME.md`, `docs/design/host-runtime-release-pointer-adr.md` and
  `deploy/systemd/beadhive-host.service`.
- The ADR's amendments are dated, not numbered. "Amendment 1" is taken to be the first one,
  Decision 1's 2026-12-06 seal-rewrite exception (ADR:193-198). The other three bear on frames and
  were read too: ADR:427-432, ADR:549-554 and ADR:560-565.
- Ran `grep` for `rollout`, `frame`, `artifact_verified`, `FRAME_REFUSAL` and
  `no_in_daemon_beat` across `src/`, `crates/`, `docs/` and `tests/`.
- Ran **read-only** probes on the factory. They printed entry names, existence tests and
  `systemctl show` properties only. Of the unit's environment they printed variable names, plus the
  values of the two path variables `BH_HOME` and `BH_CONFIG`. No secret values and no config
  contents were printed, and nothing was written, restarted or run under the real home.
- Product code was not changed, and nothing was built or executed against a home.

## Evidence

Paths are relative to the repository root unless they are absolute factory paths.

### E1 — Why adopt refuses on a frame

1. Adopt's first check on a frame reads the seal of **`current`'s** release. It refuses unless that
   seal says `artifact_verified: true`, and it also refuses `--allow-unverified-launcher` there.
   This runs before any staging (`src/beadhive/host_runtime_adopt.py:401-405`). The refusal text
   is `CATALOG_PREREQUISITE` (`host_runtime_adopt.py:77-83`).
2. With **no `current`**, `version` is `None`, so `seal` is `None` and the check refuses
   unconditionally (`host_runtime_adopt.py:402-405`). The first-pointer branch that would stage the
   running version (`host_runtime_adopt.py:419-428`) is never reached on a frame. A test pins this:
   a frame with the legacy layout refuses with nothing staged and nothing launched
   (`tests/test_host_runtime_adopt.py:373-388`, `host.staged == [] and host.launched == []`).
3. The first pointer itself is `bh-host-launch switch <v>` (`host_runtime_adopt.py:442-446`).
   It runs the staged release's own `bin/bh` under the name `bh-host-launch`
   (`src/beadhive/host_runtime_reader.py:549-565`; `host_runtime_adopt.py:691-714`).
4. That native switch refuses on a frame **before it reads anything**, first-pointer row included
   (`crates/beadhive/src/runtime/store.rs:966-972`). The first-pointer row it never reaches is at
   `store.rs:987-999`. The refusal maps to exit 5 (`crates/beadhive/src/runtime/cli.rs:292-297`,
   `cli.rs:45-46`). Two tests pin this. The unit test covers a frame that already has `current`
   (`crates/beadhive/src/runtime/tests.rs:1156-1167`, with `two()` linking `current` at
   `tests.rs:168-172`). The binary-level test covers the **first pointer** on a frame:
   `a_frame_host_refuses_switch_and_rollback` (`crates/beadhive/tests/runtime.rs:257-279`)
   seals 1.0.0 and 2.0.0 with no `current` and a `host.frame_id` config, then asserts that
   `switch 2.0.0` exits 5 with an error naming `rollout`, and that `current` and `launcher/` are
   still absent. Its seals say `artifact_verified: false` (the `SEAL` constant at
   `runtime.rs:37`). So the refusal of an **unverified** first pointer is tested. A
   **verified** first pointer on a frame is not tested, because no code path allows it yet.
5. So a frame with no `current` can never adopt. Adopt needs `current` (E1.2), only
   `bh-host-launch switch` may create it ("Python never writes `current`": `docs/HOST-RUNTIME.md`
   lines 774-776; ADR:521-526), and switch refuses on a frame (E1.4). The ADR's own migration
   expects the opposite: "on a frame, one sealed `artifact_verified: true`", then "Stage the
   **running** version … Create `current`" (ADR:641-645).
6. Adopt applies the frame rule to the seal's boolean only and does not query the catalog again
   (`host_runtime_adopt.py:203-207`, `:432`). Rust applies the same rule
   (`crates/beadhive/src/runtime/record.rs:492-494`).

### E2 — How a seal becomes verified, and whether the HQ catalog is consulted

1. `artifact_verified` is decided once, at staging, by `_verify_artifact`
   (`src/beadhive/host_runtime_stage.py:609-656`) and written into the seal
   (`host_runtime_stage.py:590-605`). The value is `True` only when the version's **manifest row
   is active** (`:622-625`) and the host's platform wheel sha256 equals the active per-artifact
   row for its Rust target (`:630-635`, `:656`). A sha256 mismatch refuses, both against the
   per-artifact row and against a pure-wheel digest (`:549-554`). The staged tree's measured
   digest must also equal the catalog's (`:570-574`).
2. **Yes, it is checked against the HQ release catalog.** On a frame, `host_catalog` first requires
   `release-check` to admit the version (`host_runtime_stage.py:846-853`). It then reads the
   per-artifact rows through the frame's own authority (`host_runtime_stage.py:859-861`;
   `src/beadhive/host_release_check.py:345-350`). Those rows are kept only when bound to the
   active manifest's measured digest (`host_runtime_stage.py:808-839`). The rows are
   `hq_release_catalog` rows in the `beadhive-artifact-<kind>[-<target>]` namespaces (ADR
   amendment ADR:549-554).
3. On a frame, staging never seals a permanent `false`. For a version >= 0.44.0
   (`FIRST_ATTESTED`, `src/beadhive/hq_release_artifact.py:115`), missing or unreadable rows make
   staging **refuse (retryable)** instead (`host_runtime_stage.py:641-649`; contract at
   `docs/HOST-RUNTIME.md:175`). A non-api, non-frame host has no catalog and seals `false`
   (`host_runtime_stage.py:636-637`, `:864-871`).
4. So 0.49.6 seals `true` on the factory exactly when the catalog holds an active 0.49.6 manifest
   row plus an active `beadhive-artifact-wheel-x86_64-unknown-linux-gnu` row whose sha256 matches
   the wheel. Staging alone (`bh host runtime stage 0.49.6`) already does this on a frame. Nothing
   in staging is frame-blocked: `stage` writes only under `releases/` (`host_runtime_stage.py:1-5`,
   `:49-50`).

### E3 — What `switch` expects from `rollout run`

1. The exit-5 text names "the parked rollout flow (`bh host runtime rollout run`)"
   (`crates/beadhive/src/runtime/store.rs:607`). Rollback refuses the same way
   (`store.rs:1131-1133`).
2. **That verb does not exist.** The `bh host runtime` group registers `status`, `switch`,
   `confirm`, `rollback`, `prune`, `stage`, `launcher-restore`, `adopt` and `unadopt`, and no
   `rollout` (`src/beadhive/host_cli.py:2858-3079`). A `rollout` grep of `host_cli.py` and
   `host_runtime_*.py` finds only the `runtime.json` settings reader
   (`src/beadhive/host_runtime_reader.py:636-637`, `:738-744`). The ADR schedules it as D13,
   after D11 (HQ rollout routes) and D12 (`rollout.pull`) (ADR:792-796). It also defers frame
   adoption to D14 (ADR:785). D14 has since landed (ADR:549-554).
3. What the rollout flow is meant to do (ADR:148, ADR:487-495): cordon, drain, wait for
   `drained`, park, wait for the frame's report, then `resume` on `confirmed` and require
   `bh host eligible`. On `rolled-back` it resumes on the old release and stops. On `held` it stops
   and leaves the frame parked. The verbs already exist as `bh host admit|cordon|drain|park|resume`
   (`host_cli.py:2331-2332`).
4. The native side has **no way** to recognise a rollout caller. It takes no flag for it
   (`crates/beadhive/src/runtime/cli.rs:194-202` lists the only options `switch` and `rollback`
   accept), and it does no HQ I/O by design (`crates/beadhive/src/runtime/frame.rs:1-15`;
   `docs/HOST-RUNTIME.md:347-355`). So even a future `rollout run` could not get past the
   `store.rs:970` refusal without a native change.
5. On a frame the commands that run are `status`, `confirm`, `hold` and `reconcile`
   (`docs/HOST-RUNTIME.md:392-399`). `confirm` has no frame check (`store.rs:1205-1211`).
   Promotion at confirm admits a frame's launcher when the seal is verified (`store.rs:838`).
6. **The health gate cannot confirm a frame switch on its own.** A frame's beat leg is always
   inconclusive until `bh-nnh6f9` (`src/beadhive/host_runtime_gate.py:283-287`, wired at
   `src/beadhive/host_daemon.py:1721`), so the switch goes `held` after `gate_s`
   (`host_runtime_gate.py:321-326`), and someone has to run confirm by hand. On a frame, a gate
   rollback that is refused with exit 5 sets `rollback_blocked` (`host_runtime_gate.py:630-631`).
   A crash-loop rollback in the launcher that is refused runs `current` instead
   (`crates/beadhive/src/runtime/launch.rs:429-433`; `docs/HOST-RUNTIME.md:474-476`).

### E4 — The factory as it is (read-only probes, 2026-12-16)

1. `~/.beadhive` resolves to `/data/bees/beadhive` (same inode). It has **no `current`, no
   `previous`, no `switch.json`, no `launcher/`, no `runtime.json` and no `adopt/`**. So E1.2
   applies: adopt refuses for lack of `current`, whatever any seal says.
2. `releases/` holds eight legacy `beadhive-0.25.4` … `beadhive-0.28.4` directories. Both readers
   skip names that are not versions (`host_runtime_stage.py:227`;
   `crates/beadhive/src/runtime/store.rs:1563-1565`), so they neither block nor count.
3. The running `bh` is `/home/bees/.local/bin/bh` at **0.49.5**. Adopt stages the **running**
   version (`host_runtime_adopt.py:422`, `:762`; `src/beadhive/process_versions.py:79-84`).
   Tags end at `v0.49.5`, so 0.49.6 has not been cut.
4. The daemon is a **system unit**, `/etc/systemd/system/beadhive-host.service`
   (`User=bees`, `Restart=on-failure`, `ProtectHome=read-only`, drop-ins `10-bd-path.conf` and
   `20-hq-sql.conf`), running `ExecStart=/home/bees/.local/bin/bh-host-daemon` with
   `BH_HOME=/data/bees/beadhive` and `BH_CONFIG=/etc/beadhive/host-daemon/config.yaml`. The ADR
   records this: "a dedicated-account system unit" (ADR:83-84), and the step-3 restart is "the one
   root step on a system unit" (ADR:647-648). There are **no** `beadhive*` user units, and
   `Linger=yes`.
5. The frame marker **differs between the two configs**. `~/.beadhive/config.yaml` has one
   `frame_id` key, while `/etc/beadhive/host-daemon/config.yaml` has none (key counts only).
   `bh-host-launch` reads `$BH_CONFIG`, else `$BH_HOME/config.yaml`
   (`crates/beadhive/src/runtime/frame.rs:35-43`, `:47-76`). The daemon reads its own config's
   `host.frame_id` (`src/beadhive/host_daemon.py:1639-1640`). So the operator's shell is a frame
   (exit 5), but a launcher or daemon started by the unit would treat the host as **not** a frame:
   it would bootstrap, roll back, and run the gate without a beat leg.

### E5 — The daemon unit after adoption

1. Adopt drives only `systemd --user` and LaunchAgent backends (`host_runtime_adopt.py:717-735`).
   On Linux outside Docker that is always `systemd-user`
   (`src/beadhive/daemon_supervisor.py:234-240`), whose units live under
   `$XDG_CONFIG_HOME/systemd/user` (`src/beadhive/daemon_platform.py:445`, `:466`, `:712-714`).
   Its prerequisites pass on the factory (user manager up, linger on: `daemon_platform.py:491-515`;
   E4.4).
2. Neither `host_runtime_adopt.py` nor `daemon_platform.py` looks at system units. The only reader
   of `/etc/systemd/system` is the report-only Frame Bridge probe
   (`src/beadhive/process_versions.py:247-254`).
3. So, once the frame refusal is fixed, adopt on the factory would **install and start a second,
   user-level daemon**. That daemon would run the launcher with `Restart=always` on the same
   `BH_HOME`, while the system unit keeps running `~/.local/bin/bh-host-daemon`. Adopt re-points
   that link to `<bin>` (`host_runtime_adopt.py:483-489`), so the system unit would also end up on
   `current`, without the launcher. The two daemons would contend for one singleton (account plus
   canonical `BH_HOME`: `src/beadhive/daemon_local_state.py:42-43`, flock at `:209`). The system
   unit's `Restart=on-failure` (E4.4) is also the policy the contract rules out for an adopted
   daemon (`docs/HOST-RUNTIME.md:791-797`).

## Verdict — **GO (needs a `crates/` grant)**

The factory can adopt and later switch, but no path that keeps the safety checks avoids
`crates/`. The deadlock is native: on a frame, `Context::switch` refuses before it can see the
first-pointer row (`store.rs:970`), and no caller can tell it that a rollout is in progress
(`cli.rs:194-202`). The two workarounds that avoid `crates/` are both rejected:

- **Python writes `current` itself.** This breaks the single-writer rule (ADR:521-526,
  `docs/HOST-RUNTIME.md:774-776`).
- **Run `bh-host-launch` with `BH_CONFIG` pointed at a config without `frame_id`.** This works
  today (E4.5) but bypasses the fail-closed frame check (`frame.rs:10-15`), and a refused safety
  check must not be routed around.

The verification half is already in place: on a frame, staging checks the HQ catalog and seals
`true` or refuses (E2). The Python adopt order (E1.2) and the system unit (E5) are fixable without
`crates/`.

## Recommendation

### The smallest change: four slices, one in `crates/`

An earlier revision split the native work into slice 1 (first pointer) and slice 4 (`--rollout`)
and numbered the `rollout run` verb slice 5. Both native parts change the same frame refusal in
`Context::switch` and must ship in the same release, so they are now **one native change,
slice 1**. The `rollout run` verb is now slice 4.

| # | Change | Where | `crates/`? |
|---|---|---|---|
| 1 | **One native change: the first pointer and a declared rollout caller on a frame.** **(1a)** In `Context::switch`, take the lock and the snapshot before the frame check. Let a frame through on the `(Pointer::Absent, RecordRead::Absent)` row only when `to`'s seal says `artifact_verified: true` (`Seal::admits_launcher(true)`, `record.rs:492-494`). This row needs no flag, because adopt runs a plain `switch <v>` (`host_runtime_adopt.py:443`). The launcher bootstrap stays off on a frame (`store.rs:789`), and adopt installs the launcher (`host_runtime_adopt.py:226-261`). **(1b)** `bh-host-launch switch` and `rollback` accept `--rollout`: add it to their allowed lists at `cli.rs:196-197` and to the `given` list. `cli.rs` sets a new `Context.rollout: bool` field. On a frame, every row other than 1a still returns `Error::Frame` unless `rollout` is set. The 1a seal check applies with or without the flag, so `--rollout` cannot create a first pointer from an unverified seal. The flag goes on `Context`, not on `Expect` or the method signatures, because `launch.rs:408-412` builds an `Expect` and calls `rollback_run`. `Context` is built only in `cli.rs:159` and `tests.rs` (`:179`, `:816`), so `launch.rs` is untouched and the launcher's crash-loop rollback still refuses on a frame (E3.6). Reword `FRAME_REFUSAL` (`store.rs:607`) to name `bh-host-launch switch <v> --rollout` (and `bh host runtime rollout run` once slice 4 lands). Keep the word `rollout` in it, because `tests/runtime.rs:268` asserts it. The flag is a declared caller, not an authority: the check reads local files only and the account owns `$BH_HOME` (`frame.rs:1-15`). It stops accidental hand switches; it does not secure anything. About 30 lines. | `crates/beadhive/src/runtime/store.rs`, `cli.rs`, `tests.rs` | **yes** |
| 2 | **Stage before the frame check in adopt.** When a frame has no `current`, stage the running version first, then apply the existing check (`:404`) to the **staged** seal before the first-pointer switch. Keep refusing `--allow-unverified-launcher` on a frame. Also enforce ADR:643-644: the staged release's measured digest must equal the one the frame reports, "so no identity changes". Today adopt makes no digest comparison at all (a `digest` grep of `host_runtime_adopt.py` is empty). Staging compares the staged tree only with the **catalog's** digest (`host_runtime_stage.py:570-574`). The frame reports `release_measurement.installed_release()["digest"]` (`src/beadhive/release_measurement.py:55-63`, the heartbeat's source at `src/beadhive/heartbeat_report.py:23`). So add a `running_digest` seam and compare it with the seal's `measured_digest`. The seal stores bare hex (`host_runtime_stage.py:594`) and the measurement is `sha256:<hex>` (`release_measurement.py:36`), so strip the prefix before comparing. Refuse on a mismatch, before the switch. Update `tests/test_host_runtime_adopt.py:373-388`: a frame refuses an unverified staged seal, refuses a digest mismatch, and adopts a verified seal with a matching digest. | `src/beadhive/host_runtime_adopt.py`, its tests | no |
| 3 | **Never add a user daemon beside a system unit.** Adopt refuses, or with an explicit `--unit=none` skips the unit step, when a system unit runs this `BH_HOME`'s daemon. The operator then applies a reviewed drop-in to `beadhive-host.service` (one `sudo`, ADR:647-648), shown below. This is the "drop-in override safety" half of `bh-dvcc4f`. | Python plus an operator runbook | no |
| 4 | **A single-frame `bh host runtime rollout run --to <v>`** (D13 without D11 and D12). It refuses unless `releases/<v>` is sealed `artifact_verified: true`. Then it runs `bh host cordon`, `drain` (and waits for `drained`), `park`, and `bh-host-launch switch <v> --rollout`. It waits for the record to leave `pending`; on a frame it goes `held` (E3.6). It reports and lets the operator choose `bh host runtime confirm` or `bh-host-launch rollback --rollout`. Then it runs `resume` and `bh host eligible`. It needs an operator amendment to ADR Decision 7 for a loop with no HQ rollout record. | `src/beadhive/host_cli.py` plus a new `host_runtime_rollout.py` | no |

The slice 3 drop-in, for example `/etc/systemd/system/beadhive-host.service.d/30-launcher.conf`:

```ini
[Service]
ExecStart=
ExecStart=/data/bees/beadhive/launcher/bh-host-launch
Restart=always
Environment=BH_UNIT_BIN_DIR=/data/bees/beadhive/bin
```

The paths are literal. systemd does not expand variables in the program path of `ExecStart=`,
and the unit sets `BH_HOME=/data/bees/beadhive` (E4.4). The launcher takes no arguments, as in
the unit that adopt renders (`daemon_platform.py:469-470`). `<bin>` is `$BH_HOME/bin` unless
`BEADHIVE_INSTALL_DIR` is set (`host_runtime_adopt.py:738-743`). Confirm that value against
`bh host runtime adopt --unit=none`'s output before applying the drop-in.

**Who passes `--rollout`.** Only slice 4's `rollout run`, plus the operator's manual
`bh-host-launch` call until slice 4 lands. The Python wrappers do **not** pass it:
`bh host runtime switch` and `rollback` build their argv from `switch_args` and `rollback_args`
(`src/beadhive/host_runtime_verbs.py:171-190`), and neither adds the flag. So both keep exiting 5
on a frame, as their help says (`host_cli.py:2877`, `:2919-2920`). The daemon's health-gate
rollback (`host_runtime_gate.py:417-420`) also does not pass it, so a refused gate rollback still
sets `rollback_blocked` (E3.6). Adding `--rollout` to those wrappers would turn the refusal of a
hand switch into a single flag. If the operator wants that, it is a later decision, not part of
this fix.

**Grant to request:** `crates/beadhive/src/runtime/{store.rs,cli.rs,tests.rs}` for slice 1 only.
No `Cargo.toml`, `Cargo.lock` or `deny.toml` changes, and no new dependencies.

**Where slice 1's tests go.** In the grant, so the grant does not change:

- In `src/runtime/tests.rs`, add a frame first-pointer case that succeeds with a verified seal
  and returns `Error::Frame` with an unverified one. The fixture already writes either kind of
  seal: `release(v, Some((verified, allow)))` at `tests.rs:107`, with `seal_json` at `:94`. Extend
  the frame test at `tests.rs:1156-1167` so that `switch` and `rollback` succeed with
  `rollout: true` and still refuse without it.
- Put the `--rollout` usage cases (accepted by `switch` and `rollback`, a usage error elsewhere)
  in `cli.rs`'s own test module (`cli.rs:504`).
- `crates/beadhive/tests/runtime.rs` is **not** edited. Its frame test (`runtime.rs:257-279`) uses
  only unverified seals and no flag, so after slice 1 it still passes unchanged, as the
  binary-level guard that an unverified first pointer on a frame exits 5. That holds as long as
  the reworded `FRAME_REFUSAL` still contains `rollout`. A binary-level positive case would need
  a verified-seal variant of `Host::release` (`runtime.rs:56-67`), and so a grant that also names
  `crates/beadhive/tests/runtime.rs`. The unit tests already cover that path, so this spike does
  not ask for it.

**Ordering: slices 1, 2 and 3 are required in the 0.49.6 release itself. Slice 4 may follow.**

- Slice 1, both parts, must be in 0.49.6. The first-pointer switch runs the adopted release's
  own `releases/<v>/bin/bh` (`host_runtime_reader.py:549-565`). Every later switch is written by
  `launcher/bh-host-launch`, which adopt copies from that same binary
  (`host_runtime_adopt.py:226-261`, `docs/HOST-RUNTIME.md:123`). Without 1a, adopt refuses
  exactly as 0.49.5 does. Without 1b, the factory adopts 0.49.6 and then has **no supported way to
  switch again**. Its own launcher refuses every later frame switch, and the only exits would be
  the rejected workarounds above. Moving to a launcher that has 1b would itself need a switch.
- Slice 2 is required, because without it adopt never reaches the native first pointer on a
  frame (E1.2).
- Slice 3 is required, because without it adopt on the factory starts a second daemon (E5.3).
- Slice 4 can follow in a later release. Until it lands, the supported manual path for every
  switch after adoption is a hand-run `bh host cordon`, `drain` (wait for `drained`) and `park`,
  then `/data/bees/beadhive/launcher/bh-host-launch switch <v> --rollout`, then
  `bh host runtime confirm` or `bh-host-launch rollback --rollout`, then `bh host resume`
  and `bh host eligible`.

`v0.49.6` is not tagged yet (E4.3), so land slices 1, 2 and 3 before cutting it.

**Factory procedure once 0.49.6 carries slices 1, 2 and 3:**

1. Wait until `bh host release-check 0.49.6` admits the release and the artifact rows have been
   imported. Until then a frame stage refuses with a retryable error (E2.3).
2. Install 0.49.6 as the running `bh`.
3. Run `bh host runtime stage 0.49.6` and check that the seal says `artifact_verified: true`.
4. Run `bh host runtime adopt --unit=none`. Slice 2 checks the measured digest here.
5. The operator applies the reviewed drop-in and restarts `beadhive-host.service` once.

**Still for the operator, outside the grant:**

- The frame-marker split (E4.5). Either add `host.frame_id` to
  `/etc/beadhive/host-daemon/config.yaml` (the daemon's gate then holds every switch for a manual
  confirm, E3.6) or accept that the unit-side launcher treats the host as a non-frame and can roll
  back by itself. This is a config decision, not code.
- The legacy `releases/beadhive-*` directories are harmless (E4.2) and can stay.

### Rehearsal plan: scratch `BH_HOME` with a fake catalog

Everything stays under `/home/bees/scratch-builds/bh-xhyo7o-rehearsal` (`$R`), never `/tmp` or
`/data`. Adopt and stage run as a Python driver that **injects** seams. The rehearsal does not use
the `bh host runtime adopt` CLI, whose default seams would reach the real user manager and
`~/.local/bin` (`host_runtime_adopt.py:746-767`). No daemon or launcher start mode runs, and
nothing calls `systemctl`. The helpers already exist in the tests: `make_wheel`, `FakeInstaller`
and the `CatalogAnswer` builder `_artifact_fx` (`tests/test_host_runtime_stage.py:51`, `:79`,
`:599-606`), the fake unit backend `Host`/`seams()` (`tests/test_host_runtime_adopt.py:50`,
`:133`), and the real
stage-switch-confirm pattern (`tests/test_host_runtime_adopt.py:1044-1111`).

1. **Snapshot the real state, to check at the end.** Record entry names under `~/.beadhive`, the
   output of `systemctl --user list-unit-files 'beadhive*'` (expect 0), and
   `systemctl show beadhive-host.service -p ExecStart -p DropInPaths`.
2. **Build the candidate binary** from the bead branch, through the light lane:
   `CARGO_TARGET_DIR=$R/target cargo build -p beadhive --bin bh`. Export
   `BH_HOST_LAUNCH_BIN=$R/target/debug/bh`, and run `bh-host-launch` as a symlink
   `$R/bin/bh-host-launch -> $BH_HOST_LAUNCH_BIN`.
3. **Set up the scratch environment.**
   - Export `BH_HOME=$R/home` and `XDG_CONFIG_HOME=$R/xdg`, and unset `BH_CONFIG` and
     `WS_CONFIG`.
   - Write `$R/home/config.yaml` with `host:\n  frame_id: rehearsal-frame\n`, a planted marker
     with no other content.
   - Create `$R/home/releases/beadhive-0.28.4/` to mirror E4.2.
   - Seams use `bin_dir=$R/bin-adopt`, `local_bin=$R/local-bin` (pre-populated with a dummy
     `bh-host-daemon` script) and the fake backend.
4. **Build the fake wheels and the fake catalog.**
   - `make_wheel($R/wheels, "0.49.6")` and `"0.49.7"`, with platform tag
     `manylinux_2_17_x86_64`. `FakeInstaller.install` copies `$BH_HOST_LAUNCH_BIN` into
     `bin/bh` and stubs the other entry points.
   - The fake catalog is `CatalogAnswer(row={"version": v, "status": "active"},
     measured_digest=None, artifacts={}, wheels={"x86_64-unknown-linux-gnu": sha256(wheel)},
     wheels_read=True)`.
   - The variants are (a) `wheels={}`, (b) a wrong sha256, (c) `status: "revoked"` and
     (d) `wheels_read=False`.
5. **Run the baseline on today's code to show the deadlock.**
   - `adopt(frame=True)` with no `current` raises the `CATALOG_PREREQUISITE` error with nothing
     staged (E1.2).
   - `stage 0.49.6` with variant OK seals `artifact_verified: true`.
   - `bh-host-launch switch 0.49.6` exits **5**, and `adopt` still refuses (E1.4, E1.5).
   - Variants (a), (b) and (d) each make a frame stage refuse with nothing left in `releases/`, and
     variant (c) refuses as revoked (E2.1, E2.3).
6. **Run the candidate adoption.**
   - `adopt(frame=True)` stages 0.49.6 (verified), with the `running_digest` seam (slice 2)
     returning the staged tree's measured digest. The first-pointer switch exits 0 and points
     `current` at `releases/0.49.6`, with no record and no native launcher bootstrap.
   - Adopt installs `launcher/bh-host-launch`, creates the `<bin>` and `local-bin` links, and calls
     the fake backend's `install` once.
   - Assert that the seal lacks `allow_unverified_launcher`, and that `$R/xdg/systemd/user` is
     empty when the system-unit guard (slice 3) is on.
7. **Run the negative cases for the candidate.**
   - A seal staged unverified (stage with `frame=lambda: False` and `CatalogAnswer(None)`), then
     adopted with `frame=True`, refuses. `--allow-unverified-launcher` on a frame refuses.
   - A verified seal whose measured digest differs from `running_digest` refuses before the
     switch, with no `current` created (ADR:643-644).
   - A frame with `switch.json` but no `current` still exits 5, and so does a frame switch when
     `current` exists and no `--rollout` is given. `rollback` without `--rollout` exits 5 too.
8. **Run the later switch for the candidate.**
   - `stage 0.49.7` (variant OK), then `bh-host-launch switch 0.49.7` exits 5. So does the
     Python wrapper, `host_runtime_verbs.delegate($R/home, "switch", switch_args("0.49.7", ...))`,
     which resolves the launcher inside the home it is given (`host_runtime_verbs.py:63-76`) and
     does not pass `--rollout`.
     `switch 0.49.7 --rollout` leaves the record `pending` and `current` at 0.49.7.
   - `hold` stands in for the gate timeout (E3.6). `confirm` then leaves `previous` at 0.49.6 and
     a launcher promoted from 0.49.7's `bin/bh`, because the seal is verified (`store.rs:838`).
   - Repeat with 0.49.8, then `rollback --rollout --reason operator-rollback`, which leaves
     `rolled-back` and `current` at 0.49.7. (`from`'s `bh config validate` is the stub; a non-zero
     exit from a release older than `CONTRACT_SINCE` is inconclusive.)
9. **Run the `rollout run` verb (slice 4)** with an injected lifecycle seam that records
   `cordon`, `drain`, `park`, `resume` and `eligible` and does no HQ I/O. Assert the order, assert
   that it stops at `held` and leaves the host parked, and assert that it refuses an unverified
   target before `cordon`.
10. **Check that the frame verdict depends on the environment (E4.5).** Run `bh-host-launch status
    --json` with `BH_CONFIG=$R/daemon-config.yaml` (no `frame_id`) and without it. Record that
    `frame` flips, as input to the operator's config decision.
11. **Tear down and verify.** Remove `$R` by explicit path, then compare against step 1: the same
    `~/.beadhive` names, still 0 user units, and unchanged `beadhive-host.service` properties.
