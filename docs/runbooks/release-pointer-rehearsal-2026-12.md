# Release pointer rehearsal, 2026-12

Bead `bh-b88bh8` (epic `bh-noaszc`). Every transition of the host release pointer
([HOST-RUNTIME.md](../HOST-RUNTIME.md), [ADR](../design/host-runtime-release-pointer-adr.md)) run
end to end on a **scratch** `BH_HOME` with the real `0.49.3`, `0.49.4` and `0.49.2` platform
wheels from PyPI. Nothing real was written: the transcript's first and last sections fingerprint
the real `~/.beadhive` layout entries, the real daemon units, the `~/.local/bin` links, the uv
tool environment and the running daemons, and assert they did not change.

Reproduce it (about 5 minutes, network for PyPI; `ROOT/run` must not exist):

```sh
scripts/rehearse-release-pointer.sh /path/to/new/scratch docs/runbooks/release-pointer-rehearsal-2026-12.md
```

The script regenerates the transcript below (between its markers) and nothing else in this page.
Every command runs under `env -i` with `HOME`, `BH_HOME` and every `XDG_*` directory inside the
scratch root (asserted per command), and a `PATH` whose first entry holds a planted fake
`systemctl`, `loginctl` and `sudo`, so no step can reach a real systemd manager, root or a
running daemon. The supervisor itself is simulated: the script starts the unit's program
(`$BH_HOME/launcher/bh-host-launch`) by hand, as systemd would.

## Outcome

| Transition | Result | Transcript |
|---|---|---|
| stage `0.49.3`, `0.49.4`, `0.49.2` (`--wheel`, platform wheels) | sealed, `artifact_verified: false` (no catalog), no pointer written | 3 |
| adopt | refused without `--allow-unverified-launcher`; with it: first pointer, launcher, links, user unit with `Restart=always`, pre-adopt unit backed up; a re-run repairs | 4 |
| switch `0.49.4`, confirm | `pending`, then `confirmed`, `previous` = `0.49.3` | 5 |
| launcher promotion | skipped at confirm (see finding 4); a repair adopt plus `reconcile` promoted it | 5 |
| switch back to `0.49.3`; config freeze | `pending`; a host config write is refused | 6 |
| forced health-gate failure | conformance regression, gate rolled back by itself: `rolled-back`, `conformance-regression`, `current` = `0.49.4`, daemon and launcher exit 75 | 6 |
| restart after the rollback | the launcher execs `0.49.4`'s daemon | 6 |
| prune (`keep: 0`) | deleted `0.49.2`; kept `current` and `previous` | 7 |
| launcher-restore | `0.49.3`'s launcher back; `promoted` untouched (record `rolled-back`) | 8 |
| unadopt | unit byte-identical to the pre-adopt unit, links back, `adopt/` and `$BH_HOME/bin` gone | 9 |
| frame host | adopt refused (unverified seal); `switch` exit 5 | 10 |
| system-level unit | not seen by adopt; a new user unit is created instead | 11 |

Not proven here, because it needs root or the real units: a real systemd manager starting,
restarting and stopping the adopted unit (`Restart=always` after the exit 75), the effect of
`Requires=beadhive-host.service` on the Frame Bridge, and staging or adopting on an enrolled frame
with a real HQ catalog.

## Findings

### 1. Adopt does not handle a system-level systemd unit

On Linux, adopt always drives the per-user backend: `_backend_factory`
(`src/beadhive/host_runtime_adopt.py:717`) maps `daemon_supervisor._platform_backend_name()`
(`daemon_supervisor.py:234`, Linux outside a container is always `systemd-user`) to
`SystemdUserSupervisorBackend`, whose unit directory is `$XDG_CONFIG_HOME/systemd/user`
(`daemon_platform.py:712`) and whose every call is `systemctl --user` (no `sudo`, no system
manager). The unit name is the daemon key's `bh-host-daemon-<hash>.service`, not
`beadhive-host.service`. Section 11 shows it on a scratch home whose daemon runs only from a
planted system unit with the factory's shape: adopt recorded `backend: systemd-user`,
`backup: null` (it saw no daemon unit), wrote a new user unit and ran
`systemctl --user enable --now` on it; the system unit is byte-identical afterwards.

On the factory (`beadhive-host.service`: `User=bees`, `BH_HOME=/data/bees/beadhive`,
`ExecStart=/home/bees/.local/bin/bh-host-daemon`, `Restart=on-failure`, the verifier through
`LoadCredential` and a root `ExecStartPre`, `ProtectSystem=strict`, drop-ins `10-bd-path.conf` and
`20-hq-sql.conf`; `bees` has linger enabled, so adopt would not refuse) a non-frame adopt would
therefore:

- start a **second** daemon from a new user unit for the same `BH_HOME`. Both have the same
  daemon key, so the second loses the singleton lock (`DaemonSingleton`, `host_daemon.py:461`)
  and exits, and `Restart=always` plus the launcher's crash-loop backoff keep retrying it. It
  also lacks the system unit's credential step and environment (`BH_CONFIG` in the unit, `PATH`
  and more in the drop-ins): the user unit carries only `HOME`, `BH_HOME` and `BH_UNIT_BIN_DIR`
  (`daemon_platform.py:297`);
- leave the system unit running, but re-point `~/.local/bin/bh-host-daemon` through
  `$BH_HOME/bin` to `current`, so its next restart runs `current`'s daemon **without the
  launcher**: no attempts, no crash-loop rollback, `Restart=on-failure` instead of `always`;
- never run `sudo`: the restart of the system unit, which the ADR's migration step 3 calls "the
  one root step on a system unit", does not happen.

The gap is in Python (`host_runtime_adopt.py` and the unit backends), not in the Rust launcher.
The ADR planned for it (Migration, "systemd (factory)": the daemon is `beadhive-host.service`)
and the implementation (`bh-2x5kma`) covers only `systemd --user` and LaunchAgent. Follow-up:
`bh-8vm3zf`.

### 2. The health gate's rollback works end to end

Section 6: the real launcher (`0.49.4`'s `bin/bh` as `bh-host-launch`) ran `0.49.3`'s real daemon
as attempt 1, the daemon reported `ready`, and a conformance run of `0.49.3` failing a check that
passed on `0.49.4` made the gate decide `rollback` at its next look. `bh-host-launch rollback` ran
`0.49.4`'s `bh config validate` (passed), wrote `rolled-back` / `conformance-regression` and moved
`current` back; the daemon drained and exited 75 and the launcher ended with 75. Started again, the
launcher exec'd `0.49.4`'s daemon. The failure was forced through a planted conformance cache,
because on a non-frame host no conformance job runs: there the gate never passes or fails on its
own and a switch holds at `gate_s` (600 s) for a manual `confirm`. The real systemd restart after
the 75 was not exercised.

### 3. Factory-specific gaps

- **The factory is a frame**, if `host.frame_id` is set in its host config (not read here; the
  rehearsal does not touch the real config). Section 10: on a frame, adopt refuses a release
  sealed `artifact_verified: false` and refuses `--allow-unverified-launcher`, and
  `bh-host-launch switch` exits 5, pointing at `bh host runtime rollout run`, which does not exist
  yet (ADR Decision 7). So a frame can neither adopt nor switch by hand until per-artifact catalog
  rows exist (ADR Decision 10, D14) and the rollout flow lands.
- **System unit**: finding 1.
- **Frame Bridge**: `beadhive-frame-bridge@factory` runs
  `/home/bees/.local/share/uv/tools/beadhive/bin/python -m beadhive.frame_bridge_factory` (its
  drop-in) as `User=beadhive-frame-bridge`, with `Requires=beadhive-host.service`. Adopt does not
  touch it (by design, ADR Decision 3), so it stays on the uv tool environment and keeps that
  environment's `uv tool install --force` upgrade, and its race, until the ADR's own-environment
  plan is carried out. The restart of `beadhive-host` at adoption restarts it too (ADR, untrialled).
- **`sudo -n` restarts**: adopt, unadopt and the verbs never call `sudo` (the planted fake recorded
  no call); every restart is `systemctl --user`. A system unit needs the operator's root step.

### 4. Smaller findings

- A release staged **before** adopt does not carry `allow_unverified_launcher` (stage copies it
  only from `current`'s seal when it stages), so its confirm skips the launcher promotion.
  Re-running `adopt --allow-unverified-launcher` records it in `current`'s seal, and
  `bh-host-launch reconcile` then promotes (section 5). Runbook order: adopt first, then stage.
- Adopt checks the supervisor prerequisites (user manager, linger) only at its last step: with
  linger off it refused after creating the first pointer, the launcher and the links (section 11),
  so a refused adopt can leave the bin links re-pointed. A re-run repairs it; `unadopt` reverses.
- `bh host ...` needs the setup check (`bh setup check`); the scratch home bypasses it with
  `BH_SKIP_SETUP_CHECK=1`. The daemon needs `host.daemon.enabled` and a verifier file.

## Transcript

<!-- transcript:begin -->

Generated by `scripts/rehearse-release-pointer.sh` on 2026-12-16T01:09:50Z with 0.49.3, 0.49.4 and
0.49.2; do not edit by hand. `$SCRATCH` is the rehearsal root; `~` is the real account's home,
only read (stat and sha256) before and after.

### 0. Safety: the scratch environment and the real host before

Every command below runs through `sx` (`env -i`): HOME, BH_HOME and every XDG directory are under
`$SCRATCH/run`, asserted before each command. PATH is the planted tools (fake `systemctl`,
`loginctl`, `sudo`, a copy of `uv`), then /usr/bin:/bin. `BH_SKIP_SETUP_CHECK=1` skips the `bh
host` setup probe (docker, git-workspace), which a scratch home cannot pass.

```console
$ sh $SCRATCH/run/tools/show-env.sh
HOME=$SCRATCH/run/home
BH_HOME=$SCRATCH/run/home/.beadhive
XDG_CONFIG_HOME=$SCRATCH/run/home/.config
XDG_DATA_HOME=$SCRATCH/run/home/.local/share
XDG_STATE_HOME=$SCRATCH/run/home/.local/state
XDG_CACHE_HOME=$SCRATCH/run/home/.cache
XDG_RUNTIME_DIR=$SCRATCH/run/xdg-runtime
systemctl -> $SCRATCH/run/tools/systemctl
loginctl -> $SCRATCH/run/tools/loginctl
sudo -> $SCRATCH/run/tools/sudo
uv -> $SCRATCH/run/tools/uv
[exit 0]
```

- PASS: HOME and BH_HOME start with $SCRATCH/run
- PASS: systemctl, loginctl and sudo resolve to the planted fakes

The real host's fingerprint is recorded now and compared at the end (section 12).

### 1. Real platform wheels from PyPI

```console
$ python3 -I $SCRATCH/run/tools/fetch_wheels.py $SCRATCH/cache/wheels manylinux_2_34_x86_64 0.49.3 0.49.4 0.49.2
beadhive-0.49.3-py3-none-manylinux_2_34_x86_64.whl sha256 22be294bb24ecd1630e4a94efc36dcb52d801b5eea8a493475646fc90c76f8a4 (matches PyPI)
beadhive-0.49.4-py3-none-manylinux_2_34_x86_64.whl sha256 059fdb79b1e9b873385c581143936bef0f4c19104b9ed24b60e4ad33baad19ef (matches PyPI)
beadhive-0.49.2-py3-none-manylinux_2_34_x86_64.whl sha256 bbe978a1eb4ecbc54647bcef89b8775f19ad746037bf80a1b15c5a7164c4b285 (matches PyPI)
[exit 0]
```

### 2. The pre-adopt install: 0.49.3 as a uv-tool-style env, bin links and a daemon unit

This mirrors today's factory: a venv holding 0.49.3 (like `uv tool install`),
`~/.local/bin/<name>` links into it, and a daemon unit written by `bh host daemon install`. A
SYSTEM-style unit like the factory's is planted at `$SCRATCH/run/etc/systemd/system` (section 11
asks what adopt does with it).

```console
$ uv venv --quiet --python 3.12 $SCRATCH/run/tool-env
[exit 0]
```

```console
$ uv pip install --quiet --python $SCRATCH/run/tool-env/bin/python beadhive @ $SCRATCH/cache/wheels/beadhive-0.49.3-py3-none-manylinux_2_34_x86_64.whl
[exit 0]
```

```console
$ $SCRATCH/run/home/.local/bin/bh --version
0.49.3
[exit 0]
```

```console
$ $SCRATCH/run/home/.local/bin/bh config init
wrote $SCRATCH/run/home/.beadhive/config.yaml
wrote $SCRATCH/run/home/.beadhive/docker-compose.yml
wrote $SCRATCH/run/home/.beadhive/docker-compose.otel.yml
wrote $SCRATCH/run/home/.beadhive/.env.example
wrote $SCRATCH/run/home/.beadhive/host.yaml
wrote $SCRATCH/run/home/.beadhive/ws (seeded workspace.toml)
✓ edit $SCRATCH/run/home/.beadhive/config.yaml and copy .env.example → .env
[exit 0]
```

```console
$ $SCRATCH/run/home/.local/bin/bh config set host.daemon.port 59403
✓ host.daemon.port = 59403
[exit 0]
```

```console
$ $SCRATCH/run/tool-env/bin/python -I $SCRATCH/run/tools/provision_verifier.py $SCRATCH/run/home/.beadhive/daemon-verifier.json
provisioned an owner-only verifier at $SCRATCH/run/home/.beadhive/daemon-verifier.json (bearer discarded)
[exit 0]
```

```console
$ $SCRATCH/run/home/.local/bin/bh config set host.daemon.auth.credential_file $SCRATCH/run/home/.beadhive/daemon-verifier.json
✓ host.daemon.auth.credential_file = '$SCRATCH/run/home/.beadhive/daemon-verifier.json'
[exit 0]
```

```console
$ $SCRATCH/run/home/.local/bin/bh config set host.daemon.enabled true
✓ host.daemon.enabled = True
[exit 0]
```

```console
$ $SCRATCH/run/home/.local/bin/bh host daemon install
install: systemd user manager is available and linger is enabled; is-active=inactive is-enabled=enabled
[exit 0]
```

`pre-adopt user unit bh-host-daemon-11ee71b41a1d1a329825.service`:

```text
[Unit]
Description=Beadhive host daemon
After=network-online.target
Wants=network-online.target
StartLimitIntervalSec=600
StartLimitBurst=20

[Service]
Type=simple
Environment="HOME=$SCRATCH/run/home"
Environment="BH_HOME=$SCRATCH/run/home/.beadhive"
WorkingDirectory=$SCRATCH/run/home
ExecStart=$SCRATCH/run/home/.local/bin/bh-host-daemon
Restart=on-failure
RestartSec=2
KillSignal=SIGTERM
KillMode=control-group
TimeoutStopSec=30

[Install]
WantedBy=default.target
```

Supervisor calls (planted fake `systemctl`/`loginctl`) and `sudo` calls since the last look:

```text
systemctl --user show-environment
loginctl show-user 8335 -p Linger --value
systemctl --user daemon-reload
systemctl --user enable --now bh-host-daemon-11ee71b41a1d1a329825.service
systemctl --user show-environment
loginctl show-user 8335 -p Linger --value
systemctl --user is-active bh-host-daemon-11ee71b41a1d1a329825.service
systemctl --user is-enabled bh-host-daemon-11ee71b41a1d1a329825.service
sudo: (none)
```

### 3. Stage 0.49.3, 0.49.4 and 0.49.2 (platform wheels, --wheel)

```console
$ $SCRATCH/run/home/.local/bin/bh host runtime stage 0.49.3 --wheel $SCRATCH/cache/wheels/beadhive-0.49.3-py3-none-manylinux_2_34_x86_64.whl
warning: no release catalog on this host: the staged payload is not verified against one (catalog_row null)
Using CPython 3.12.13
Creating virtual environment at: $SCRATCH/run/home/.beadhive/releases/0.49.3
Using Python 3.12.13 environment at: $SCRATCH/run/home/.beadhive/releases/0.49.3
Resolved 75 packages in 23ms
Prepared 1 package in 114ms
Installed 75 packages in 88ms
Bytecode compiled 4219 files in 794ms
✓ config is valid (schema v1).
staged release 0.49.3 at $SCRATCH/run/home/.beadhive/releases/0.49.3
[exit 0]
```

```console
$ $SCRATCH/run/home/.local/bin/bh host runtime stage 0.49.4 --wheel $SCRATCH/cache/wheels/beadhive-0.49.4-py3-none-manylinux_2_34_x86_64.whl
warning: no release catalog on this host: the staged payload is not verified against one (catalog_row null)
Using CPython 3.12.13
Creating virtual environment at: $SCRATCH/run/home/.beadhive/releases/0.49.4
Using Python 3.12.13 environment at: $SCRATCH/run/home/.beadhive/releases/0.49.4
Resolved 75 packages in 23ms
Prepared 1 package in 121ms
Installed 75 packages in 86ms
Bytecode compiled 4221 files in 788ms
✓ config is valid (schema v1).
staged release 0.49.4 at $SCRATCH/run/home/.beadhive/releases/0.49.4
[exit 0]
```

```console
$ $SCRATCH/run/home/.local/bin/bh host runtime stage 0.49.2 --wheel $SCRATCH/cache/wheels/beadhive-0.49.2-py3-none-manylinux_2_34_x86_64.whl
warning: no release catalog on this host: the staged payload is not verified against one (catalog_row null)
Using CPython 3.12.13
Creating virtual environment at: $SCRATCH/run/home/.beadhive/releases/0.49.2
Using Python 3.12.13 environment at: $SCRATCH/run/home/.beadhive/releases/0.49.2
Resolved 75 packages in 22ms
Prepared 1 package in 133ms
Installed 75 packages in 70ms
Bytecode compiled 4215 files in 794ms
✓ config is valid (schema v1).
staged release 0.49.2 at $SCRATCH/run/home/.beadhive/releases/0.49.2
[exit 0]
```

- seal of 0.49.3: artifact_verified=false allow_unverified_launcher=null catalog_row=null
- seal of 0.49.4: artifact_verified=false allow_unverified_launcher=null catalog_row=null
- seal of 0.49.2: artifact_verified=false allow_unverified_launcher=null catalog_row=null

- PASS: stage wrote no pointer, record or launcher

```console
$ $SCRATCH/run/home/.local/bin/bh host runtime status
home: $SCRATCH/run/home/.beadhive
launcher: none (no launcher and no release to run it from)
record: absent; reconcile row: no-record
[exit 0]
```

### 4. Adopt

Without the flag adopt refuses: the seals are artifact_verified false (no catalog on this host).

```console
$ $SCRATCH/run/home/.local/bin/bh host runtime adopt
adopt refused: the seal of 0.49.3 is artifact_verified: false (staging found no matching per-artifact catalog row), so its launcher is trusted on build provenance alone; pass --allow-unverified-launcher to adopt it on this non-frame host
[exit 1]
```

```console
$ $SCRATCH/run/home/.local/bin/bh host runtime adopt --allow-unverified-launcher
adopted release 0.49.3: $SCRATCH/run/home/.config/systemd/user/bh-host-daemon-11ee71b41a1d1a329825.service now runs the launcher
  recorded allow_unverified_launcher: true in the seal of 0.49.3
  current -> releases/0.49.3 (first pointer)
  launcher/bh-host-launch already present: kept as it is
[exit 0]
```

```text
current  -> releases/0.49.3
previous -> (absent)
switch.json: absent
launcher/bh-host-launch = releases/0.49.3/bin/bh (sha256 44c7e6bdca97b32b)
launcher/promoted: absent
releases: 0.49.2 0.49.3 0.49.4 
```

`adopt/adopt.json`:

```text
{
  "adopted_at": "2026-12-16T01:10:54Z",
  "applied": true,
  "bin_dir": "$SCRATCH/run/home/.beadhive/bin",
  "created_bin_dir": true,
  "format": 1,
  "launcher": "$SCRATCH/run/home/.beadhive/launcher/bh-host-launch",
  "links": [
    {
      "aside": null,
      "path": "$SCRATCH/run/home/.beadhive/bin/bh",
      "target": "$SCRATCH/run/home/.beadhive/current/bin/bh"
    },
    {
      "aside": null,
      "path": "$SCRATCH/run/home/.beadhive/bin/bh-mcp",
      "target": "$SCRATCH/run/home/.beadhive/current/bin/bh-mcp"
    },
    {
      "aside": null,
      "path": "$SCRATCH/run/home/.beadhive/bin/bh-host-daemon",
      "target": "$SCRATCH/run/home/.beadhive/current/bin/bh-host-daemon"
    },
    {
      "aside": null,
      "path": "$SCRATCH/run/home/.beadhive/bin/beadlog",
      "target": "$SCRATCH/run/home/.beadhive/current/bin/beadlog"
    },
    {
      "aside": null,
      "path": "$SCRATCH/run/home/.beadhive/bin/beadhive-frame-bridge",
      "target": "$SCRATCH/run/home/.beadhive/current/bin/beadhive-frame-bridge"
    },
    {
      "aside": "$SCRATCH/run/home/.local/bin/bh.pre-adopt",
      "path": "$SCRATCH/run/home/.local/bin/bh",
      "target": "$SCRATCH/run/home/.beadhive/bin/bh"
    },
    {
      "aside": "$SCRATCH/run/home/.local/bin/bh-mcp.pre-adopt",
      "path": "$SCRATCH/run/home/.local/bin/bh-mcp",
      "target": "$SCRATCH/run/home/.beadhive/bin/bh-mcp"
    },
    {
      "aside": "$SCRATCH/run/home/.local/bin/bh-host-daemon.pre-adopt",
      "path": "$SCRATCH/run/home/.local/bin/bh-host-daemon",
      "target": "$SCRATCH/run/home/.beadhive/bin/bh-host-daemon"
    },
    {
      "aside": "$SCRATCH/run/home/.local/bin/beadlog.pre-adopt",
      "path": "$SCRATCH/run/home/.local/bin/beadlog",
      "target": "$SCRATCH/run/home/.beadhive/bin/beadlog"
    },
    {
      "aside": "$SCRATCH/run/home/.local/bin/beadhive-frame-bridge.pre-adopt",
      "path": "$SCRATCH/run/home/.local/bin/beadhive-frame-bridge",
      "target": "$SCRATCH/run/home/.beadhive/bin/beadhive-frame-bridge"
    }
  ],
  "local_bin": "$SCRATCH/run/home/.local/bin",
  "release": "0.49.3",
  "unit": {
    "backend": "systemd-user",
    "backup": "$SCRATCH/run/home/.beadhive/adopt/units/bh-host-daemon-11ee71b41a1d1a329825.service",
    "path": "$SCRATCH/run/home/.config/systemd/user/bh-host-daemon-11ee71b41a1d1a329825.service"
  }
}
```

`launcher-fronted user unit bh-host-daemon-11ee71b41a1d1a329825.service`:

```text
[Unit]
Description=Beadhive host daemon
After=network-online.target
Wants=network-online.target
StartLimitIntervalSec=600
StartLimitBurst=20

[Service]
Type=simple
Environment="HOME=$SCRATCH/run/home"
Environment="BH_HOME=$SCRATCH/run/home/.beadhive"
Environment="BH_UNIT_BIN_DIR=$SCRATCH/run/home/.beadhive/bin"
WorkingDirectory=$SCRATCH/run/home
ExecStart=$SCRATCH/run/home/.beadhive/launcher/bh-host-launch
Restart=always
RestartSec=2
KillSignal=SIGTERM
KillMode=control-group
TimeoutStopSec=30

[Install]
WantedBy=default.target
```

Supervisor calls (planted fake `systemctl`/`loginctl`) and `sudo` calls since the last look:

```text
systemctl --user show-environment
loginctl show-user 8335 -p Linger --value
systemctl --user daemon-reload
systemctl --user try-restart bh-host-daemon-11ee71b41a1d1a329825.service
systemctl --user enable --now bh-host-daemon-11ee71b41a1d1a329825.service
systemctl --user show-environment
loginctl show-user 8335 -p Linger --value
systemctl --user is-active bh-host-daemon-11ee71b41a1d1a329825.service
systemctl --user is-enabled bh-host-daemon-11ee71b41a1d1a329825.service
sudo: (none)
```

- links: $SCRATCH/run/home/.local/bin/bh -> $SCRATCH/run/home/.beadhive/bin/bh;
  $SCRATCH/run/home/.beadhive/bin/bh -> $SCRATCH/run/home/.beadhive/current/bin/bh; the tool env's
  link moved aside: $SCRATCH/run/home/.local/bin/bh.pre-adopt -> $SCRATCH/run/tool-env/bin/bh
- PASS: the unit runs the launcher and restarts unconditionally
- PASS: Restart=always
- PASS: the planted system unit is untouched
- PASS: adopt ran no sudo

A second adopt is a repair: idempotent, it keeps the first unit backup and reloads the unit.

```console
$ $SCRATCH/run/home/.local/bin/bh host runtime adopt --allow-unverified-launcher
adopted release 0.49.3: $SCRATCH/run/home/.config/systemd/user/bh-host-daemon-11ee71b41a1d1a329825.service now runs the launcher
  launcher/bh-host-launch already present: kept as it is
  already adopted: repairing
[exit 0]
```

Supervisor calls (planted fake `systemctl`/`loginctl`) and `sudo` calls since the last look:

```text
systemctl --user show-environment
loginctl show-user 8335 -p Linger --value
systemctl --user daemon-reload
systemctl --user try-restart bh-host-daemon-11ee71b41a1d1a329825.service
systemctl --user enable --now bh-host-daemon-11ee71b41a1d1a329825.service
systemctl --user show-environment
loginctl show-user 8335 -p Linger --value
systemctl --user is-active bh-host-daemon-11ee71b41a1d1a329825.service
systemctl --user is-enabled bh-host-daemon-11ee71b41a1d1a329825.service
sudo: (none)
```

```console
$ $SCRATCH/run/home/.beadhive/bin/bh --version
0.49.3
[exit 0]
```

### 5. Switch to 0.49.4 and confirm

```console
$ $SCRATCH/run/home/.beadhive/bin/bh host runtime switch 0.49.4
switch 0.49.3 -> 0.49.4 is pending
[exit 0]
```

```text
current  -> releases/0.49.4
previous -> (absent)
switch.json: state=pending reason=null from=0.49.3 to=0.49.4 attempt=0/null failures=0
launcher/bh-host-launch = releases/0.49.3/bin/bh (sha256 44c7e6bdca97b32b)
launcher/promoted: absent
releases: 0.49.2 0.49.3 0.49.4 
```

```console
$ $SCRATCH/run/home/.beadhive/bin/bh host runtime status
home      $SCRATCH/run/home/.beadhive
frame     false (host.frame_id is not set)
current   releases/0.49.4
previous  absent
switch    pending 0.49.3 -> 0.49.4 (nonce 60da321d989fb10be1de760c7d9cc0e2, attempt 0, failures 0)
state     in-progress
launcher  installed
releases
  0.49.2
  0.49.3
  0.49.4  (current)
[exit 0]
```

```console
$ $SCRATCH/run/home/.beadhive/bin/bh host runtime confirm
confirmed 0.49.3 -> 0.49.4
  launcher promotion skipped: the seal of 0.49.4 does not pass the launcher rule (artifact_verified is false and allow_unverified_launcher is not set)
[exit 0]
```

```text
current  -> releases/0.49.4
previous -> releases/0.49.3
switch.json: state=confirmed reason=null from=0.49.3 to=0.49.4 attempt=0/null failures=0
launcher/bh-host-launch = releases/0.49.3/bin/bh (sha256 44c7e6bdca97b32b)
launcher/promoted: absent
releases: 0.49.2 0.49.3 0.49.4 
```

- PASS: previous names 0.49.3

The confirm skipped the launcher promotion: 0.49.4 was staged before adopt, so its seal does not
carry allow_unverified_launcher (stage carries the flag only from current's seal at staging time).
A repair adopt records it in 0.49.4's seal, and reconcile's confirmed row then promotes the
launcher.

```console
$ $SCRATCH/run/home/.beadhive/bin/bh host runtime adopt --allow-unverified-launcher
adopted release 0.49.4: $SCRATCH/run/home/.config/systemd/user/bh-host-daemon-11ee71b41a1d1a329825.service now runs the launcher
  recorded allow_unverified_launcher: true in the seal of 0.49.4
  launcher/bh-host-launch already present: kept as it is
  already adopted: repairing
[exit 0]
```

```console
$ $SCRATCH/run/home/.beadhive/launcher/bh-host-launch reconcile
consistent (settled)
[exit 0]
```

```text
current  -> releases/0.49.4
previous -> releases/0.49.3
switch.json: state=confirmed reason=null from=0.49.3 to=0.49.4 attempt=0/null failures=0
launcher/bh-host-launch = releases/0.49.4/bin/bh (sha256 c426bc0d2d4bc662)
launcher/bh-host-launch.previous sha256 44c7e6bdca97b32b
launcher/promoted: 60da321d989fb10be1de760c7d9cc0e2
releases: 0.49.2 0.49.3 0.49.4 
```

- PASS: the launcher is now 0.49.4's bin/bh
- PASS: launcher/bh-host-launch.previous is 0.49.3's bin/bh

Supervisor calls (planted fake `systemctl`/`loginctl`) and `sudo` calls since the last look:

```text
systemctl --user show-environment
loginctl show-user 8335 -p Linger --value
systemctl --user daemon-reload
systemctl --user try-restart bh-host-daemon-11ee71b41a1d1a329825.service
systemctl --user enable --now bh-host-daemon-11ee71b41a1d1a329825.service
systemctl --user show-environment
loginctl show-user 8335 -p Linger --value
systemctl --user is-active bh-host-daemon-11ee71b41a1d1a329825.service
systemctl --user is-enabled bh-host-daemon-11ee71b41a1d1a329825.service
sudo: (none)
```

### 6. Switch back to 0.49.3; a forced health-gate failure rolls it back automatically

The launcher (the unit's program) runs as the supervisor would start it. Before it starts, the
conformance cache holds a passing run of 0.49.4 (the baseline the gate captures). Once 0.49.3's
daemon reports ready, a run of 0.49.3 with one check failing that passed on 0.49.4 is written: a
conformance regression, the gate's explicit failure.

```console
$ $SCRATCH/run/home/.beadhive/bin/bh host runtime switch 0.49.3
switch 0.49.4 -> 0.49.3 is pending
[exit 0]
```

```text
current  -> releases/0.49.3
previous -> releases/0.49.3
switch.json: state=pending reason=null from=0.49.4 to=0.49.3 attempt=0/null failures=0
launcher/bh-host-launch = releases/0.49.4/bin/bh (sha256 c426bc0d2d4bc662)
launcher/bh-host-launch.previous sha256 44c7e6bdca97b32b
launcher/promoted: 60da321d989fb10be1de760c7d9cc0e2
releases: 0.49.2 0.49.3 0.49.4 
```

While the switch is unconfirmed the host config is frozen (from must still read it for a
rollback):

```console
$ $SCRATCH/run/home/.beadhive/bin/bh config set host.daemon.port 59403
✗ host config writes are frozen while the switch 0.49.4 -> 0.49.3 is `pending`: 0.49.4 must still be able to read the host config for a rollback. Finish the switch first (`bh host runtime confirm`, or `bh host runtime rollback`, fix the config, switch again)
[exit 1]
```

```console
$ python3 -I $SCRATCH/run/tools/conformance.py $SCRATCH/run/home/.beadhive/heartbeat/conformance.json 0.49.4
{"format": "beadhive/heartbeat-conformance/v1", "measured_at": "2026-12-16T01:11:24+00:00", "duration_seconds": 0.1, "checks": [{"id": "host-config-partition", "status": "pass"}, {"id": "hives-ready", "status": "pass"}], "release": "0.49.4"}
[exit 0]
```

Launcher started (the unit's ExecStart, BH_UNIT_BIN_DIR=$BH_HOME/bin).

```text
current  -> releases/0.49.3
previous -> releases/0.49.3
switch.json: state=pending reason=null from=0.49.4 to=0.49.3 attempt=1/ready failures=0
launcher/bh-host-launch = releases/0.49.4/bin/bh (sha256 c426bc0d2d4bc662)
launcher/bh-host-launch.previous sha256 44c7e6bdca97b32b
launcher/promoted: 60da321d989fb10be1de760c7d9cc0e2
releases: 0.49.2 0.49.3 0.49.4 
```

```console
$ python3 -I $SCRATCH/run/tools/conformance.py $SCRATCH/run/home/.beadhive/heartbeat/conformance.json 0.49.3 hives-ready
{"format": "beadhive/heartbeat-conformance/v1", "measured_at": "2026-12-16T01:11:30+00:00", "duration_seconds": 0.1, "checks": [{"id": "host-config-partition", "status": "pass"}, {"id": "hives-ready", "status": "fail"}], "release": "0.49.3"}
[exit 0]
```

Launcher exited with status 75 (75 = EX_TEMPFAIL: the supervisor restarts it, now on from).

Daemon and launcher log, gate and launcher lines:

```text
{"event": "bh-host-launch ready: attempt 1 of 0.49.4 -> 0.49.3 reported ready", "level": "info", "timestamp": "2026-12-16T01:11:28.135036Z"}
{"event": "health gate failed for 0.49.3 (conformance-regression): hives-ready pass on 0.49.4 and fail on 0.49.3", "level": "error", "timestamp": "2026-12-16T01:11:33.102232Z"}
{"event": "bh-host-launch rollback: \u2713 config is valid (schema v1).\nrolled back 0.49.3 -> 0.49.4 (conformance-regression)", "level": "info", "timestamp": "2026-12-16T01:11:36.519876Z"}
```

```text
current  -> releases/0.49.4
previous -> releases/0.49.3
switch.json: state=rolled-back reason=conformance-regression from=0.49.4 to=0.49.3 attempt=1/ready failures=0
launcher/bh-host-launch = releases/0.49.4/bin/bh (sha256 c426bc0d2d4bc662)
launcher/bh-host-launch.previous sha256 44c7e6bdca97b32b
launcher/promoted: 60da321d989fb10be1de760c7d9cc0e2
releases: 0.49.2 0.49.3 0.49.4 
```

- PASS: the record is rolled-back, reason conformance-regression
- PASS: current is 0.49.4 again (the previous release)
- PASS: the launcher ended with 75

```console
$ $SCRATCH/run/home/.beadhive/bin/bh host runtime status
home      $SCRATCH/run/home/.beadhive
frame     false (host.frame_id is not set)
current   releases/0.49.4
previous  releases/0.49.3
switch    rolled-back 0.49.4 -> 0.49.3, reason conformance-regression (nonce 3f990b86d12fa84329fba8c4c7a277d3, attempt 1, failures 0)
state     settled
launcher  installed, promoted for 60da321d989fb10be1de760c7d9cc0e2
releases
  0.49.2
  0.49.3  (previous)
  0.49.4  (current)
[exit 0]
```

Restart=always: the supervisor starts the unit's program again. Outside a switch the launcher
execs current's daemon (0.49.4); it is stopped again with TERM, by pid.

- pid 3822882 runs: $SCRATCH/run/home/.beadhive/releases/0.49.4/bin/python
  $SCRATCH/run/home/.beadhive/releases/0.49.4/bin/bh-host-daemon
- PASS: the restarted daemon is 0.49.4's

Supervisor calls (planted fake `systemctl`/`loginctl`) and `sudo` calls since the last look:

```text
(none)
sudo: (none)
```

### 7. Prune

runtime.json keep 0: prune keeps only the protected releases (current, previous).

```console
$ cat $SCRATCH/run/home/.beadhive/runtime.json
{"keep": 0}
[exit 0]
```

```console
$ $SCRATCH/run/home/.beadhive/bin/bh host runtime prune --dry-run
prune plan (nothing deleted)
  0.49.2: would delete
  0.49.3: kept: protected
  0.49.4: kept: protected
[exit 0]
```

```console
$ $SCRATCH/run/home/.beadhive/bin/bh host runtime prune
deleted 1 release(s)
  0.49.2: deleted
  0.49.3: kept: protected
  0.49.4: kept: protected
[exit 0]
```

```text
current  -> releases/0.49.4
previous -> releases/0.49.3
switch.json: state=rolled-back reason=conformance-regression from=0.49.4 to=0.49.3 attempt=1/ready failures=0
launcher/bh-host-launch = releases/0.49.4/bin/bh (sha256 c426bc0d2d4bc662)
launcher/bh-host-launch.previous sha256 44c7e6bdca97b32b
launcher/promoted: 60da321d989fb10be1de760c7d9cc0e2
releases: 0.49.3 0.49.4 
```

- PASS: 0.49.2 is pruned
- PASS: 0.49.3 and 0.49.4 are kept (previous and current)

### 8. launcher-restore

```console
$ $SCRATCH/run/home/.beadhive/bin/bh host runtime launcher-restore
restored $SCRATCH/run/home/.beadhive/launcher/bh-host-launch from $SCRATCH/run/home/.beadhive/launcher/bh-host-launch.previous
  the switch is rolled-back, not confirmed: launcher/promoted is unchanged, so its confirm still promotes
[exit 0]
```

```text
current  -> releases/0.49.4
previous -> releases/0.49.3
switch.json: state=rolled-back reason=conformance-regression from=0.49.4 to=0.49.3 attempt=1/ready failures=0
launcher/bh-host-launch = releases/0.49.3/bin/bh (sha256 44c7e6bdca97b32b)
launcher/bh-host-launch.previous sha256 44c7e6bdca97b32b
launcher/promoted: 60da321d989fb10be1de760c7d9cc0e2
releases: 0.49.3 0.49.4 
```

- PASS: the launcher is 0.49.3's bin/bh again

```console
$ $SCRATCH/run/home/.beadhive/launcher/bh-host-launch status
home      $SCRATCH/run/home/.beadhive
frame     false (host.frame_id is not set)
current   releases/0.49.4
previous  releases/0.49.3
switch    rolled-back 0.49.4 -> 0.49.3, reason conformance-regression (nonce 3f990b86d12fa84329fba8c4c7a277d3, attempt 1, failures 0)
state     settled
launcher  installed, promoted for 60da321d989fb10be1de760c7d9cc0e2
releases
  0.49.3  (previous)
  0.49.4  (current)
[exit 0]
```

### 9. Unadopt

```console
$ $SCRATCH/run/home/.beadhive/bin/bh host runtime unadopt
unadopted: $SCRATCH/run/home/.config/systemd/user/bh-host-daemon-11ee71b41a1d1a329825.service restored
  restored $SCRATCH/run/home/.config/systemd/user/bh-host-daemon-11ee71b41a1d1a329825.service from its pre-adopt backup
  restarted $SCRATCH/run/home/.config/systemd/user/bh-host-daemon-11ee71b41a1d1a329825.service with the pre-adopt links in place
  current, releases/ and launcher/ are kept; bh host runtime adopt re-adopts
[exit 0]
```

Supervisor calls (planted fake `systemctl`/`loginctl`) and `sudo` calls since the last look:

```text
systemctl --user show-environment
loginctl show-user 8335 -p Linger --value
systemctl --user daemon-reload
systemctl --user try-restart bh-host-daemon-11ee71b41a1d1a329825.service
systemctl --user enable --now bh-host-daemon-11ee71b41a1d1a329825.service
systemctl --user show-environment
loginctl show-user 8335 -p Linger --value
systemctl --user is-active bh-host-daemon-11ee71b41a1d1a329825.service
systemctl --user is-enabled bh-host-daemon-11ee71b41a1d1a329825.service
systemctl --user show-environment
loginctl show-user 8335 -p Linger --value
systemctl --user try-restart bh-host-daemon-11ee71b41a1d1a329825.service
sudo: (none)
```

`restored user unit bh-host-daemon-11ee71b41a1d1a329825.service`:

```text
[Unit]
Description=Beadhive host daemon
After=network-online.target
Wants=network-online.target
StartLimitIntervalSec=600
StartLimitBurst=20

[Service]
Type=simple
Environment="HOME=$SCRATCH/run/home"
Environment="BH_HOME=$SCRATCH/run/home/.beadhive"
WorkingDirectory=$SCRATCH/run/home
ExecStart=$SCRATCH/run/home/.local/bin/bh-host-daemon
Restart=on-failure
RestartSec=2
KillSignal=SIGTERM
KillMode=control-group
TimeoutStopSec=30

[Install]
WantedBy=default.target
```

- PASS: the unit is byte-identical to the pre-adopt unit
- PASS: $SCRATCH/run/home/.local/bin/bh points at the tool env again
- PASS: adopt/ is gone
- PASS: $BH_HOME/bin (created by adopt) is gone

```console
$ $SCRATCH/run/home/.local/bin/bh --version
0.49.3
[exit 0]
```

```text
current  -> releases/0.49.4
previous -> releases/0.49.3
switch.json: state=rolled-back reason=conformance-regression from=0.49.4 to=0.49.3 attempt=1/ready failures=0
launcher/bh-host-launch = releases/0.49.3/bin/bh (sha256 44c7e6bdca97b32b)
launcher/bh-host-launch.previous sha256 44c7e6bdca97b32b
launcher/promoted: 60da321d989fb10be1de760c7d9cc0e2
releases: 0.49.3 0.49.4 
```

### 10. A frame host: adopt and switch refuse

The factory is enrolled as a frame (host.frame_id). Planted in the scratch host config, the same
scratch home refuses both verbs.

```console
$ $SCRATCH/run/home/.local/bin/bh config set host.frame_id rehearsal-frame
✓ host.frame_id = 'rehearsal-frame'
[exit 0]
```

```console
$ $SCRATCH/run/home/.local/bin/bh host runtime adopt --allow-unverified-launcher
adopt refused: this host is a frame: a frame adopts the launcher only from a release sealed artifact_verified: true, and that needs per-artifact catalog rows (hq_release_artifact: version, target, kind, sha256; host runtime ADR Decision 10, follow-up D14) with a row matching this host's wheel and an active manifest row, checked by bh host runtime stage; --allow-unverified-launcher is for non-frame hosts only
[exit 1]
```

```console
$ $SCRATCH/run/home/.beadhive/launcher/bh-host-launch switch 0.49.3
bh-host-launch switch: this host holds a frame grant (host.frame_id is set): a frame switches through the parked rollout flow (`bh host runtime rollout run`), not by hand
[exit 5]
```

```console
$ $SCRATCH/run/home/.local/bin/bh config unset host.frame_id
✓ unset host.frame_id
[exit 0]
```

### 11. A system-level daemon unit (the factory's shape)

A second scratch home whose daemon runs only from the planted SYSTEM unit (no user unit), like
beadhive-host.service on the factory. Adopt is run from the tool env, as on the factory.

`planted system unit`:

```text
# Planted SYSTEM unit with the factory's shape (beadhive-host.service), never loaded anywhere.
[Unit]
Description=Beadhive host daemon (system unit, rehearsal plant)
[Service]
Type=simple
User=bees
Environment=BH_HOME=$SCRATCH/run/factory-home/.beadhive
ExecStart=$SCRATCH/run/factory-home/.local/bin/bh-host-daemon
Restart=on-failure
RestartSec=3s
[Install]
WantedBy=multi-user.target
```

```console
$ $SCRATCH/run/factory-home/.local/bin/bh config init
wrote $SCRATCH/run/factory-home/.beadhive/config.yaml
wrote $SCRATCH/run/factory-home/.beadhive/docker-compose.yml
wrote $SCRATCH/run/factory-home/.beadhive/docker-compose.otel.yml
wrote $SCRATCH/run/factory-home/.beadhive/.env.example
wrote $SCRATCH/run/factory-home/.beadhive/host.yaml
wrote $SCRATCH/run/factory-home/.beadhive/ws (seeded workspace.toml)
✓ edit $SCRATCH/run/factory-home/.beadhive/config.yaml and copy .env.example → .env
[exit 0]
```

```console
$ $SCRATCH/run/factory-home/.local/bin/bh host runtime stage 0.49.3 --wheel $SCRATCH/cache/wheels/beadhive-0.49.3-py3-none-manylinux_2_34_x86_64.whl
warning: no release catalog on this host: the staged payload is not verified against one (catalog_row null)
Using CPython 3.12.13
Creating virtual environment at: $SCRATCH/run/factory-home/.beadhive/releases/0.49.3
Using Python 3.12.13 environment at: $SCRATCH/run/factory-home/.beadhive/releases/0.49.3
Resolved 75 packages in 28ms
Prepared 1 package in 113ms
Installed 75 packages in 83ms
Bytecode compiled 4219 files in 1.05s
✓ config is valid (schema v1).
staged release 0.49.3 at $SCRATCH/run/factory-home/.beadhive/releases/0.49.3
[exit 0]
```

Linger off (no boot-persistent user manager): adopt refuses at the unit step.

```console
$ $SCRATCH/run/factory-home/.local/bin/bh host runtime adopt --allow-unverified-launcher
adopt refused: systemd user manager is not boot-persistent; an administrator must run loginctl enable-linger 8335
[exit 1]
```

Supervisor calls (planted fake `systemctl`/`loginctl`) and `sudo` calls since the last look:

```text
systemctl --user show-environment
loginctl show-user 8335 -p Linger --value
sudo: (none)
```

```text
current  -> releases/0.49.3
previous -> (absent)
switch.json: absent
launcher/bh-host-launch = releases/0.49.3/bin/bh (sha256 44c7e6bdca97b32b)
launcher/promoted: absent
releases: 0.49.3 
```

- the refusal came after the first pointer, the launcher and the links:
  $SCRATCH/run/factory-home/.local/bin/bh-host-daemon ->
  $SCRATCH/run/factory-home/.beadhive/bin/bh-host-daemon

Linger on: adopt succeeds, but on a user unit it creates; the system unit is not looked at.

```console
$ $SCRATCH/run/factory-home/.local/bin/bh host runtime adopt --allow-unverified-launcher
adopted release 0.49.3: $SCRATCH/run/factory-home/.config/systemd/user/bh-host-daemon-9cb85098e30dbc694472.service now runs the launcher
  launcher/bh-host-launch already present: kept as it is
  already adopted: repairing
[exit 0]
```

Supervisor calls (planted fake `systemctl`/`loginctl`) and `sudo` calls since the last look:

```text
systemctl --user show-environment
loginctl show-user 8335 -p Linger --value
systemctl --user daemon-reload
systemctl --user enable --now bh-host-daemon-9cb85098e30dbc694472.service
systemctl --user show-environment
loginctl show-user 8335 -p Linger --value
systemctl --user is-active bh-host-daemon-9cb85098e30dbc694472.service
systemctl --user is-enabled bh-host-daemon-9cb85098e30dbc694472.service
sudo: (none)
```

`adopt/adopt.json`:

```text
{
  "adopted_at": "2026-12-16T01:12:32Z",
  "applied": true,
  "bin_dir": "$SCRATCH/run/factory-home/.beadhive/bin",
  "created_bin_dir": true,
  "format": 1,
  "launcher": "$SCRATCH/run/factory-home/.beadhive/launcher/bh-host-launch",
  "links": [
    {
      "aside": null,
      "path": "$SCRATCH/run/factory-home/.beadhive/bin/bh",
      "target": "$SCRATCH/run/factory-home/.beadhive/current/bin/bh"
    },
    {
      "aside": null,
      "path": "$SCRATCH/run/factory-home/.beadhive/bin/bh-mcp",
      "target": "$SCRATCH/run/factory-home/.beadhive/current/bin/bh-mcp"
    },
    {
      "aside": null,
      "path": "$SCRATCH/run/factory-home/.beadhive/bin/bh-host-daemon",
      "target": "$SCRATCH/run/factory-home/.beadhive/current/bin/bh-host-daemon"
    },
    {
      "aside": null,
      "path": "$SCRATCH/run/factory-home/.beadhive/bin/beadlog",
      "target": "$SCRATCH/run/factory-home/.beadhive/current/bin/beadlog"
    },
    {
      "aside": null,
      "path": "$SCRATCH/run/factory-home/.beadhive/bin/beadhive-frame-bridge",
      "target": "$SCRATCH/run/factory-home/.beadhive/current/bin/beadhive-frame-bridge"
    },
    {
      "aside": "$SCRATCH/run/factory-home/.local/bin/bh.pre-adopt",
      "path": "$SCRATCH/run/factory-home/.local/bin/bh",
      "target": "$SCRATCH/run/factory-home/.beadhive/bin/bh"
    },
    {
      "aside": "$SCRATCH/run/factory-home/.local/bin/bh-mcp.pre-adopt",
      "path": "$SCRATCH/run/factory-home/.local/bin/bh-mcp",
      "target": "$SCRATCH/run/factory-home/.beadhive/bin/bh-mcp"
    },
    {
      "aside": "$SCRATCH/run/factory-home/.local/bin/bh-host-daemon.pre-adopt",
      "path": "$SCRATCH/run/factory-home/.local/bin/bh-host-daemon",
      "target": "$SCRATCH/run/factory-home/.beadhive/bin/bh-host-daemon"
    },
    {
      "aside": "$SCRATCH/run/factory-home/.local/bin/beadlog.pre-adopt",
      "path": "$SCRATCH/run/factory-home/.local/bin/beadlog",
      "target": "$SCRATCH/run/factory-home/.beadhive/bin/beadlog"
    },
    {
      "aside": "$SCRATCH/run/factory-home/.local/bin/beadhive-frame-bridge.pre-adopt",
      "path": "$SCRATCH/run/factory-home/.local/bin/beadhive-frame-bridge",
      "target": "$SCRATCH/run/factory-home/.beadhive/bin/beadhive-frame-bridge"
    }
  ],
  "local_bin": "$SCRATCH/run/factory-home/.local/bin",
  "release": "0.49.3",
  "unit": {
    "backend": "systemd-user",
    "backup": null,
    "path": "$SCRATCH/run/factory-home/.config/systemd/user/bh-host-daemon-9cb85098e30dbc694472.service"
  }
}
```

`the user unit adopt created (bh-host-daemon-9cb85098e30dbc694472.service)`:

```text
[Unit]
Description=Beadhive host daemon
After=network-online.target
Wants=network-online.target
StartLimitIntervalSec=600
StartLimitBurst=20

[Service]
Type=simple
Environment="HOME=$SCRATCH/run/factory-home"
Environment="BH_HOME=$SCRATCH/run/factory-home/.beadhive"
Environment="BH_UNIT_BIN_DIR=$SCRATCH/run/factory-home/.beadhive/bin"
WorkingDirectory=$SCRATCH/run/factory-home
ExecStart=$SCRATCH/run/factory-home/.beadhive/launcher/bh-host-launch
Restart=always
RestartSec=2
KillSignal=SIGTERM
KillMode=control-group
TimeoutStopSec=30

[Install]
WantedBy=default.target
```

- PASS: adopt recorded no unit backup (it saw no daemon unit)
- PASS: adopt's backend is systemd-user
- PASS: the planted system unit is byte-identical
- PASS: adopt ran no sudo
- the system unit's ExecStart ($SCRATCH/run/factory-home/.local/bin/bh-host-daemon) now resolves
  through: $SCRATCH/run/factory-home/.beadhive/bin/bh-host-daemon ->
  $SCRATCH/run/factory-home/.beadhive/current/bin/bh-host-daemon

```console
$ $SCRATCH/run/factory-home/.beadhive/bin/bh host runtime unadopt
unadopted: $SCRATCH/run/factory-home/.config/systemd/user/bh-host-daemon-9cb85098e30dbc694472.service restored
  removed $SCRATCH/run/factory-home/.config/systemd/user/bh-host-daemon-9cb85098e30dbc694472.service (there was no daemon unit before adopt)
  current, releases/ and launcher/ are kept; bh host runtime adopt re-adopts
[exit 0]
```

Supervisor calls (planted fake `systemctl`/`loginctl`) and `sudo` calls since the last look:

```text
systemctl --user show-environment
loginctl show-user 8335 -p Linger --value
systemctl --user disable --now bh-host-daemon-9cb85098e30dbc694472.service
systemctl --user daemon-reload
systemctl --user show-environment
loginctl show-user 8335 -p Linger --value
systemctl --user is-active bh-host-daemon-9cb85098e30dbc694472.service
systemctl --user is-enabled bh-host-daemon-9cb85098e30dbc694472.service
sudo: (none)
```

- PASS: unadopt removed the user unit adopt created

### 12. Safety: the real host after

```text
real-bh/releases directory 1732180 1792563745
real-bh/current absent
real-bh/previous absent
real-bh/switch.json absent
real-bh/switch.lock absent
real-bh/runtime.json absent
real-bh/start-history.json absent
real-bh/launcher absent
real-bh/adopt absent
real-bh/bin absent
/etc/systemd/system/beadhive-host.service c1014074cf8a118d 1790104901
/etc/systemd/system/beadhive-frame-bridge@.service 9483701ad7cafcdd 1790105517
~/.local/bin/bh symbolic link 1465687 1797379965
~/.local/bin/bh-mcp symbolic link 1444679 1797379965
~/.local/bin/bh-host-daemon symbolic link 1465686 1797379965
~/.local/bin/beadlog symbolic link 1510650 1797379965
~/.local/bin/beadhive-frame-bridge symbolic link 1510651 1797379965
~/.local/share/uv/tools/beadhive directory 2134556 1797379965
process 2502018 started 1797379966
process 2502036 started 1797379966
```

- PASS: the real BH_HOME layout entries, daemon units, bin links, uv tool env and running daemons
  are unchanged
- PASS: no rehearsal command ran sudo

Rehearsal complete.

<!-- transcript:end -->
