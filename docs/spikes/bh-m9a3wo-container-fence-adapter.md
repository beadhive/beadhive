# Spike `bh-m9a3wo` — can a container adapter hold trust ADR section 7's four fence checks on GHA?

**Bead:** `bh-m9a3wo` · **Seat:** `dev/fence` · **Type:** research-only (no product code)
**Feeds decision on:** `bh-1ln07x`, the decision bead of epic `bh-ozhgz0` (retire the home-grown
isolation fence), seeded by `bh-6kgf7j` direction C

## Question

Can a container adapter on the isolation-runner port (`bh-6wwwg3`, `scripts/isolation.py`) hold
the four fence checks of trust ADR section 7 (`flag`, `home_hidden`, `git_readonly`,
`network_closed`) inside a GitHub-hosted job, record a mechanism the verifier can allow-list
(the ADR's `container:<runtime>`), and so replace the bubblewrap layer? And once the local keys
run remotely (`bh-9ch7do`) and the Dolt fixtures run in containers (`bh-b7lqh1`), which duties of
`scripts/isolation.py` are still needed on the factory?

Not asked: changing the signing or verifier trust boundary beyond section 7, editing
`validate-dispatch.yml` or any product file, or accepting the amendment drafted here. The
prototype is test-only and opt-in (`docs/spikes/artifacts/bh-m9a3wo/`).

## Method

1. **Read.** Trust ADR section 7, Amendment F1 and Amendment RR
   (`docs/design/remote-verdict-trust-adr.md:609-783`, `:2583-`); section 6's `fence` field
   (`:486`); the port and both adapters (`scripts/isolation.py`), the front door
   (`scripts/isolate`), the profile file (`scripts/isolation-profiles.toml`), the validator's
   fence (`scripts/validate_runner.py` `cmd_fence`, `cmd_run`), the setup action
   (`.github/actions/validate-setup/action.yml`) and `validate-dispatch.yml`'s `shard` and
   `shard-unfenced` jobs. The readers of `fence.mechanism`: `fence_from_proof`
   (`src/beadhive/bootstrap/remote_validation.py:138`), the verdict and attestation schemas
   (`src/beadhive/modules/work/domain/remote_attestation.py:273-295`, name rule `NAME_PATTERN`,
   `remote_validation.py:152`) and the trust config's `fence_mechanisms` validator
   (`src/beadhive/modules/config/contracts.py`, `ValidationTrustConfig._mechanisms`).
2. **Prototype adapter** (`container_adapter.py`). A `ContainerRunner` with the port's
   `IsolationRunner` shape. It loads the port by file path (as the validator does) and reuses
   everything runtime-agnostic: the `gate` profile and its allow-list, the fence variables, the
   fence marker, the POSIX probe script `_FENCE_PROBE_SCRIPT`, `parse_probe_output` and
   `fence_proof`. Only the argv is new: `docker run` (or `podman run`) with `--network none`,
   `--read-only`, `--cap-drop ALL`, `--security-opt no-new-privileges`, the caller's uid
   (`--user`, or podman's `--userns=keep-id`), read-only binds of the host's `/usr`, `/opt`,
   `/nix` and a few `/etc` files (the toolchain), a tmpfs `$HOME` with the profile's toolchain
   dirs re-bound read-only, the checkout writable with `.git` and `.beads` read-only, the report
   dir and uv cache writable, and an **anonymous volume** at `/tmp` as the scratch root
   (`TMPDIR` and `XDG_RUNTIME_DIR`). Environment values reach the container by name (`-e NAME`),
   never in argv. `prove()` plants a marker in the real `$HOME` and runs the port's probe script
   in a container built from the same arguments as the command. The image is `ubuntu:24.04`
   pinned by digest (`sha256:541f4bc6…`).
3. **Probe driver** (`gha_probe.py`), playing the validator on the bare runner. Experiments:
   e1 facts; e2 the four checks per runtime; e3 four negative controls (each fence property
   removed in turn); e4 containment facts inside the container, plus the daemon's own record
   (`docker inspect`); e5 lifetime (G12-G15) and e5p G12 and G13 under podman; e6 bubblewrap nested
   in the container; e7 `just attest-hq-storage` in the container, against the validator's bwrap
   fence; e8 a validator-started Dolt sidecar reached over loopback; e9 start-up cost; e10 the
   mechanism spelling through the product's readers (`mechanism_names.py`).
4. **GHA, through `validate/*` refs.** As `bh-b7lqh1` did: a throwaway wrapper commit (the bead
   branch's commit, plus `gha-fence-probe.yaml` as a workflow, minus `validate.yml`, built with a
   temporary index so the bead branch never held it) pushed to
   `refs/heads/bh/validate/spike-m9a3wo-<sha12>`. Run 1,
   [51168300686](https://github.com/beadhive/beadhive/actions/runs/51168300686) (wrapper
   `faacb48bca3b`), ran e1-e10. Run 2,
   [51169386581](https://github.com/beadhive/beadhive/actions/runs/51169386581) (wrapper
   `33b6daef844c`, ref `…-podman-…`), reran only e1, e2, e5p and e6 after a podman fix. Both on
   `ubuntu-24.04` (image `20261129.29.1`, kernel 7.0.0-1018-aws, 4 CPUs, Docker 28.0.4, rootless
   Podman 4.9.3 with crun), after `validate-setup` (key `hq-storage`, which also sets
   `kernel.apparmor_restrict_unprivileged_userns=0`). Nothing was written, signed or ingested as a
   verdict. Both refs were deleted after their runs were read (Evidence 14).
5. **Factory dry run** of the same driver (Docker 29.7.1, Debian 13 kernel 6.12.111, 32 CPUs),
   strictly one experiment set at a time with `free -g` showing 30 GB available before each, the
   validator fence's scratch on disk (`BH_SPIKE_FENCE_TMPDIR`), not `/tmp`. Its JSONs come from
   several partial invocations of the driver while it was being fixed; each file is the last run
   of its experiment.
6. **Hygiene.** Planted dummy secrets only, reported by name (`grep` of every committed result
   for the dummy values finds none). Every container and volume the probe started carried the
   label `bh-spike=m9a3wo` and was removed; the last step lists survivors (none, both hosts).
   `docker ps -a` on the factory afterwards shows only `gateway-*` and `buildx_buildkit_*`, and
   the pulled `ubuntu:24.04` image was removed again. A `dist/` that e7's `uv build` wrote into
   the worktree was removed. No config was read or written, no slot override was set.

Results: `docs/spikes/artifacts/bh-m9a3wo/results/{gha-run1,gha-run2,factory}/` (one JSON per
experiment; the e7 logs and each GHA run's probe-step log as `*.log.json`, one string per line,
because the impact map owns no `.log` under `docs/spikes`; each GHA run's step timings in
`run.json`).

## Evidence

1. **The four checks hold inside a Docker container on the runner** (run 1, `e2-checks-docker`).
   The port's own probe script printed, inside the container:

   ```text
   flag=pass
   home_hidden=pass
   git_readonly=pass
   network_closed=pass
   ```

   The port's `fence_proof` made it
   `{"state": "fenced", "mechanism": "container-docker", "checks": {all four true}, "reasons": []}`
   and the product's verdict reader (`fence_from_proof`) returned `fenced` / `container-docker`.
   Run 2 repeated it. The factory gave the same four `pass` lines.

2. **Each check fails when its property is removed** (run 1, `e3-controls`; factory alike):

   | Control (one property removed) | Probe output | Proof |
   |---|---|---|
   | `no-marker`: `BH_HERMETIC_FENCE` not set | `flag=fail`, the other three `pass` | unfenced: "check flag failed" |
   | `share-home`: the real `$HOME` bound instead of a tmpfs | `home_hidden=fail` | unfenced: "check home_hidden failed" |
   | `git-writable`: `.git` (factory: the linked common dir) writable | `git_readonly=fail` | unfenced: "check git_readonly failed" |
   | `network-bridge`: `--network bridge` | `network_closed=fail` | unfenced: "check network_closed failed" |

   So the checks are not vacuous in a container: each tracks the one flag it is about. One
   factory detail: with the common dir simply not mounted, `git_readonly` reported `skip`, which
   the proof counts as "not asserted" (unfenced): fail-closed, as for bwrap.

3. **Rootless Podman holds them too** (run 2, `e2-checks-podman`): four `pass`, proof `fenced`,
   mechanism `container-podman`. Run 1 had failed before any check ran: podman's `--tmpfs`
   refuses `uid=`/`gid=` ("unknown mount option \"uid=1001\""), so the adapter now gives podman
   a `mode=1777` tmpfs `$HOME`. On the factory rootless podman does not start at all (its
   `newuidmap` is not setuid: "should have setuid or have filecaps setuid"), so podman was only
   measured on GHA.

4. **The ADR's spelling `container:<runtime>` can never count** (`e10-names`, both hosts, the
   product's own functions):

   | Mechanism | Port proof (`fence_proof`) | Verdict (`fence_from_proof`) | Schema name rule | Trust config `fence_mechanisms` |
   |---|---|---|---|---|
   | `container:docker` | **unfenced**, mechanism `null` | **unfenced**, `null` | refused | **accepted** |
   | `container-docker` | fenced | fenced | ok | accepted |
   | `container.docker` | fenced | fenced | ok | accepted |
   | `sysctl` (today) | fenced | fenced | ok | accepted |

   The port (`_is_name`), the verdict reader (`contract.is_name`) and the shard schema
   (`_name()`, `NAME_PATTERN = ^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$`) all refuse a colon, so a
   proof naming `container:docker` reads "no fence mechanism". The config validator accepts it
   (it checks only blank, whitespace and repeats), so an operator could allow-list a name no
   verdict can ever carry, and every container verdict would stay advisory.

5. **F1's containment facts hold, most of them by construction** (run 1, `e4-contain`, factory
   alike). Inside the fenced container:
   - no container-runtime socket and no host socket under `/run`: all of `/var/run/docker.sock`,
     `/run/docker.sock`, containerd, podman (rootful and rootless), `/run/user/1001/bus`, the
     system bus and `/run/systemd/private` are absent; `find /run /var/run -type s` finds 0;
     `/proc/net/unix` lists 0 sockets in the container's network namespace; a `connect()` to the
     docker socket fails with `FileNotFoundError`; the host's `docker` CLI (visible through the
     `/usr` bind) answers "no daemon";
   - `CapInh/CapPrm/CapEff/CapBnd/CapAmb` all `0000000000000000`, `NoNewPrivs: 1`,
     `Seccomp: 2`; `sudo -n true` is refused;
   - `/`, `/usr`, `/etc`, `/opt` and `/var` are read-only;
   - the validator's proof directory (`$RUNNER_TEMP/bh-validate/fence`) and the runner's
     file-command files behind `GITHUB_ENV` and `GITHUB_OUTPUT` are absent (nothing mounts
     them), as F1 requires of the bwrap fence, whose tmpfs `$HOME` hides them;
   - 4 pids are visible (the container's own); no TTY ("not a tty");
   - planted dummies: `SPIKE_PLANTED_SECRET`, `GITHUB_TOKEN`, `ACTIONS_RUNTIME_TOKEN` and
     `BH_HQ_OPERATOR_KEY` are absent; `BH_SPIKE_PLANTED_SECRET` is **present**, because the
     `gate` profile passes the whole `BH_` prefix and the name is not in `unset_env`. That is the
     port's allow-list, identical under bwrap; the container neither causes nor fixes it;
   - a file the container wrote into the checkout is owned on the host by uid 1001 (the runner;
     on the factory, 8335), so no root-owned tree lands on the host.

   The daemon records the same fence out of band (`e4b-inspect`): `NetworkMode: none`,
   `ReadonlyRootfs: true`, `CapDrop: [ALL]`, `Privileged: false`, `User: 1001:1001`,
   `SecurityOpt: [no-new-privileges]`, `IpcMode: private`, every bind but the checkout, uv cache
   and `/tmp` volume `RW: false`, and only allow-listed environment names. bwrap has no such
   second witness.

6. **Lifetime: G12, G14 and G15 hold; G13 does not** (`e5-lifetime`, `e5p`):

   | Guarantee | Experiment | GHA (Docker) | GHA (Podman) | Factory (Docker) |
   |---|---|---|---|---|
   | G12, orphans die with the run | the command backgrounds a `setsid` child and exits | 0 host processes with its token, 0 containers left | 0 / 0 | 0 / 0 |
   | G13, die with the parent | SIGKILL of the adapter's whole process group (adapter + CLI) | container **still running 20 s later** (`docker wait` timed out, 124); its volume kept until `rm -f -v` | **still running 20 s later** (124) | **still running 20 s later** (124) |
   | G14, signal teardown | SIGTERM to the adapter | adapter exit -15, 0 containers, 0 volumes left | not run | -15, 0 containers left |
   | G15, scratch removed | a `chmod -R a-w` tree in `$TMPDIR`, normal exit | volumes before 0, after 0; no `bh-hermetic-*` on the host | not run | 1 before (not ours), 1 after |

   So the read-only-tree leak (`bh-6kgf7j` path 1) cannot happen with the volume scratch: the
   daemon removes the volume as root. The SIGKILL leak (path 2) moves from tmpfs to the Docker
   root (disk on both hosts) and persists until something removes the container: neither the
   CLI nor conmon stops a container whose client died. That is the same gap Ryuk closes for
   testcontainers (`bh-b7lqh1` Evidence 7), and the one `bwrap --die-with-parent` closes today.

7. **The candidate's own fence cannot nest in the container, and the obvious workaround reads as
   unfenced** (`e6-nesting`, `e7-key`). bubblewrap inside the Docker container fails: "No
   permissions to create new namespace" (Docker's seccomp and capability set; both hosts).
   Inside rootless podman it gets further and fails at "Can't mount proc on /newroot/proc:
   Operation not permitted". The front door (`./scripts/isolate --profile gate -- true`) exits 1
   in both. A key's recipe goes through that front door (43 lines in the justfile), so:

   | `just attest-hq-storage` | rc | Wall (GHA / factory) | JUnit | Log marker | Verdict fence |
   |---|---|---|---|---|---|
   | in the container, as is | **1** (nested bwrap) | 1.3 s / 3.3 s | none | none | `fenced`, but red |
   | in the container, inner front door `BH_ISOLATION=none` | 0 (269 passed, 5 skipped) | 8.2 s / 15.4 s | 1 file | `hermetic: DISABLED` | **`unfenced`** (forced by `UNFENCED_MARKERS`) |
   | the validator's bwrap fence (today) | 0 | 8.6 s / 18.2 s | 1 file | none | `fenced`, mechanism `sysctl` (factory `userns`) |

   With the inner front door off, the key runs green and as fast in the container as under
   bwrap (n = 1 each), including its Dolt tests on loopback, but `fence_from_proof` forces
   `unfenced` on the `hermetic: DISABLED` line. The front door needs a pass-through mode for an
   outer container fence that prints neither `UNFENCED_MARKERS` line: a product change.

8. **A validator-started sidecar keeps `network_closed`** (`e8-sidecar`, both hosts). The
   validator started `dolt sql-server` (the runner's own `/opt/bh-validate/bin/dolt`) in its own
   `--network none` container, and the fenced container joined that network namespace
   (`--network container:<sidecar>`). Inside it the four checks all passed, and a client on
   `127.0.0.1:3307` read the MySQL greeting (78 bytes, protocol 10, server version 8.0.33). The
   fenced container cannot start containers itself (Evidence 5: no socket), so
   testcontainers-python cannot run inside any fence, bwrap or container (both hide the socket).
   A shared namespace is how fixtures that need a server can still be fenced.

9. **`--init` and a host `/usr` do not mix** (factory). Docker injects its init at
   `/sbin/docker-init`, which is `/usr/sbin` in the image, and the read-only host `/usr` bind
   shadows it: "exec: \"/sbin/docker-init\": stat /sbin/docker-init: no such file or directory".
   `--init` works without the `/usr` bind. The prototype runs without `--init`, so the command
   is the container's pid 1; G12 holds anyway (pid 1's exit kills the namespace, Evidence 6), and
   teardown uses `rm -f`, which does not depend on pid 1 handling `SIGTERM`. Not re-tested on
   GHA.

10. **Start-up cost** (`e9-overhead`, 5 runs each, medians): GHA `docker run … true` 0.086 s,
    the adapter's full plan 0.092 s, the validator's bwrap fence 0.064 s; factory 0.444 s,
    0.473 s, 0.177 s. The proof costs one more container start per leg. Small next to a key, and
    measured on an otherwise idle runner only.

11. **What runs on the bare runner stays the validator's.** The probe process held the docker
    socket (the runner user is in group `docker`, as it already has passwordless `sudo`), and no
    container it started could reach it (Evidence 5). The proof file was written on the host
    before the command started, at a path no mount exposes, by the same probe script and proof
    writer the bwrap adapter uses. This is F1's arrangement with the runtime swapped; nothing
    about the attest job, signing or the artifact binding changes.

12. **What `scripts/isolation.py` does, and who holds each duty after the move.** "Container" is
    the adapter above on GHA; "runner" is the ephemeral hosted VM; "testcontainers" is
    `bh-b7lqh1`'s backend; "port" means the duty is runtime-agnostic and stays in the port.

    | # | Duty (code) | Held by after the move | Evidence | What stays on the factory |
    |---|---|---|---|---|
    | 1 | Front door: `--profile` parsing, profile file schema, exit 125 before the command (`main`, `parse_args`, `load_profiles`) | **port: stays** (selects the container adapter) | e2 used it unchanged | stays |
    | 2 | Adapter selection, loud unfenced paths G18/G19 (`select_runner`) | **port: stays**, gains `container` and an outer-fence pass-through | e7 | stays |
    | 3 | Env allow-list G17 (`apply_env_policy`; also read by `validation_key_runner` for unfenced steps) | **port: stays**; the container passes the same names by `-e NAME` | e4, e4b | stays (the key runner needs it even with no fence) |
    | 4 | Scratch root `bh-hermetic-*` under `TMPDIR`, write check, removal once (`create_scratch`, `cleanup_once`; G9, G15) | **container**: an anonymous volume at `/tmp`, removed by the daemon with `--rm`; **runner** discards the rest | e5 g15, e4b | only the `none` adapter (macOS) and bwrap need it; the read-only-tree leak goes with them |
    | 5 | Fence variables `HOME`, `TMPDIR`, `XDG_RUNTIME_DIR` (`fence_variables`) | **port: stays** (three names the adapter sets) | e4b `EnvNames` | stays |
    | 6 | Fence marker and `inside_fence` (read by `oracle_cases.require_fence`, demos, `test_localloop`) | **port: stays**; the container adapter must set it | e3 `no-marker` | stays |
    | 7 | The bwrap argv: read-only root, binds, tmpfs `$HOME`/`/tmp`, `--unshare-all` (`BwrapRunner.plan`; G1-G8, G10, G11, G21) | **container** (`ContainerRunner.plan`, mapping in its docstring) | e2, e3, e4b | needed only where bwrap stays |
    | 8 | Cache-locality helper (runs the checkout's Python outside the fence) | dropped on GHA (the validator already turns it off); a container binds the uv cache | e7 | local performance only, if a local fence keeps it |
    | 9 | The fence proof: probe script, parser, `fence_proof`, leg merge under a lock, refusing a writable proof path | **port: stays**, reused verbatim by the container | e2 | stays |
    | 10 | Naming the mechanism (`fence_mechanism_of`: `setuid`, `userns`, `sysctl`, `apparmor`) | **container**: `container-<runtime>`, spelled without a colon | e10 | needed only where bwrap stays |
    | 11 | Signal teardown, process group, bounded escalation (`_FenceLifecycle`; G14) | **container adapter**, smaller: on INT/TERM/HUP remove the container, then die by the signal | e5 g14 | stays, in the adapter |
    | 12 | PID namespace and subreaper handshake (`_become_subreaper`, `_reap_orphans`; G12) | **container** (its PID namespace) | e5 g12 | needed only where bwrap stays |
    | 13 | Die with the parent (`--die-with-parent`; G13) | **not held by the container** (Docker and Podman). On GHA the **runner** bounds it (the VM ends with the job). testcontainers' Ryuk holds it only for the fixture containers it starts | e5 g13, e5p | **still needed**: a label sweep of dead owners' containers, or keep bwrap locally |
    | 14 | Private `/run`, masked runtime sockets, `--new-session` (F1, `bh-jye5h0`) | **container** by construction (nothing mounted, no TTY) | e4 | needed only where bwrap stays |
    | 15 | Read-only `.git`, `.beads`, linked common dir (G3, G4; profile `readonly_checkout_state`) | **container** (the same list, as read-only binds) | e2 `git_readonly`, e3 | stays as a profile field |
    | 16 | `bwrap_usable` (tests that nest a fence skip by capability) | **port: stays** while the bwrap adapter does; inside a container nested bwrap is unusable, so those tests skip | e6 | stays |
    | 17 | The validator's fence and the setup's download containment (`validate_runner.py fence [--share-network]`, explicit `bwrap`, exit 125 without it) | **container adapter** selected explicitly, no fallback; the containment becomes the same container on a bridge network | e2 (not measured for `uv sync`) | — |

    Duties 1-3, 5, 6, 9 and 15 are the port's and stay whatever the runtime. 4, 7, 10, 12 and 14
    are bwrap's argv and its scratch, and go wherever bwrap goes. 11 shrinks. 13 is the one a
    container does not hold.

13. **The factory still runs fenced keys after both other spikes.** `bh-9ch7do` (Evidence 11):
    the stateful probe always runs fenced locally (35 runs since 2026-12-15); any remote red,
    timeout, refusal or capacity overflow reruns the key locally (`on_remote_red: local`); and the
    `union`, `postland` and `molecule` columns never accept a remote verdict. `bh-b7lqh1` moves
    the Dolt servers into containers but leaves `bd serve` and its proxy on the host, and a
    fenced run cannot use testcontainers at all (Evidence 8). So the factory needs a local fence
    for those runs: bwrap as today, or this adapter, which on a long-lived host needs duty 13's
    sweep.

14. **Both validate refs were deleted.** `git push origin --delete` of
    `refs/heads/bh/validate/spike-m9a3wo-faacb48bca3b` and
    `refs/heads/bh/validate/spike-m9a3wo-podman-33b6daef844c`; afterwards
    `git ls-remote origin 'refs/heads/bh/validate/spike-m9a3wo*'` printed nothing and the
    branches API answered 404 for both. Neither wrapper commit is on the bead branch.

**Not measured.** A key run through `validate_runner.py run` and `validate-dispatch.yml` with
this adapter (only a hand-built `just attest-hq-storage`, n = 1 per configuration, one key); the
setup's `uv sync` containment in a container; the sharded heavy keys (`stateful`,
`integration`) and their nested legs; peak memory; the attest job carrying `container-docker`
to an accepted verdict (nothing was signed); the artifact-squatting residuals (unchanged by the
runtime, not re-examined); `--init` on GHA; arm64 runners; macOS; whether the runner removes a
running user container when a job is cancelled; and escapes through the kernel, runc, crun or
the daemon, which are outside the four checks exactly as bwrap bugs are.

## Verdict — **GO (partial)**: a container holds all four checks on GHA; the factory still needs a fence

**What is a GO.** A Docker container (and rootless Podman) on a GitHub-hosted runner holds all
four section 7 checks, asserted by the port's own probe script inside a container built from the
command's own arguments, and each check fails when its one property is removed (Evidence 1-3).
It also holds every F1 containment fact probed (no runtime or `/run` socket, the proof
directory and the runner's file-command files out of reach, every capability dropped, no new
privileges), and the daemon's `inspect` records the fence a second time (Evidence 5). The proof
writer, the leg merge and the verdict reader work unchanged. On GHA the bwrap layer can retire
behind three enablers, all small:

1. **The mechanism is spelled `container-<runtime>`**, not `container:<runtime>`: the colon is
   refused by the port, the verdict reader and the schema, so a container proof would read
   "no fence mechanism" forever while the config happily accepts the name (Evidence 4).
2. **The front door gets an outer-fence pass-through.** Nested bwrap cannot start in the
   container, and `BH_ISOLATION=none` prints `hermetic: DISABLED`, which forces `unfenced`
   (Evidence 7).
3. **A new validator digest** for the adapter module, allow-listed by the operator (section 4).

**The NO-GO part: what a container cannot hold.** None of the four checks. The fence guarantee
a container does not hold is **G13, die-with-parent**: a SIGKILLed client leaves the container
and its scratch volume running (Docker and Podman alike, Evidence 6). It is not a section 7
check, and on GHA the ephemeral runner holds it (the VM ends with the job). On the factory,
which still runs fenced keys (Evidence 13), nothing holds it. The alternative there: keep bwrap
as the local adapter (its scratch leak then needs its own fix, for example a disk `TMPDIR`), or
run the container adapter locally with a run-start sweep of
labelled containers whose owner is dead, a sweep `bh-6kgf7j` would have to accept. The second
limit is not a check either: **a fenced key cannot start containers**, so testcontainers-backed
fixtures cannot run inside any fence. The alternative is validator-started sidecars sharing the
fenced container's loopback namespace, which keeps `network_closed` (Evidence 8).

So `scripts/isolation.py` shrinks to the port (duties 1-3, 5, 6, 9, 11, 15, 16) plus the
container adapter; its scratch handling (duty 4) goes from GHA with bwrap. It does not retire on
the factory until the factory runs no fenced key or the decision accepts a container sweep.

## Recommendation

**1. The drafted section 7 amendment (not accepted, not proposed, not edited into the ADR).**
For the decision bead `bh-1ln07x` to propose, or not:

> **Amendment CF (draft 2026-12-22): the container fence mechanism.** When proposed, it goes
> under section 7 as a `####` heading beside Amendment F1.
>
> **Status: Draft.** Not proposed and not accepted. **Bead:** `bh-m9a3wo`. **Amends:** this
> section's fourth bullet ("The fence will change") and, by its last bullet, section 4's
> validator path set.
>
> - **The mechanism is named `container-<runtime>`** (`container-docker`, `container-podman`),
>   never `container:<runtime>`: `fence.mechanism` follows the shared name rule
>   (`^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$`), which refuses a colon. The trust config refuses a
>   `fence_mechanisms` entry that breaks that rule, so no allow-list can name a mechanism no
>   verdict can carry.
> - **"Fenced" keeps its meaning.** The validator's copy of the port runs the same four checks,
>   with the same probe script, in a container created from the same run arguments as the key's
>   command, only the command differing, and records the proof outside every mount before the
>   command starts, exactly as F1 requires of the bwrap fence. A run that cannot create the
>   container exits 125 and the key does not run; there is no fallback to bwrap or to no fence.
> - **The container contract**, pinned by the contract kit rather than by the proof: no network
>   but loopback (`--network none`, or the namespace of a validator-started sidecar that is
>   itself `--network none`); a read-only root; every capability dropped; no new privileges;
>   the runner's uid (rootful) or the caller's mapped uid (rootless); no container-runtime socket
>   and no host path under `/run` mounted; writable mounts limited to the checkout, the report
>   directory, the uv cache and an anonymous scratch volume; the checkout's `.git`, `.beads` and
>   common dir read-only; the image pinned by digest, the digest a constant of the adapter. The
>   proof records the image digest and the runtime's version beside the four checks.
> - **The runtime socket is the validator's.** On a fenced key's runner no candidate code runs
>   where it can reach the socket. The setup's download containment is the same container on a
>   bridge network, never the host network.
> - **Nesting.** Inside a container fence the candidate's own front door does not start
>   bubblewrap; it passes its legs through without printing a `running UNFENCED` or
>   `hermetic: DISABLED` line. This grants the candidate nothing: an inner front door can make a
>   key read as unfenced, never as fenced, because the proof is the validator's.
> - **Lifetime is not one of the four checks.** A container outlives a SIGKILLed client. On a
>   hosted runner the job's end bounds it. Any long-lived host that runs the adapter labels its
>   containers and removes, at run start, those whose owner is dead.
> - **Fixtures.** A fenced key cannot start containers. Servers its tests need are started by the
>   validator as sidecars whose network namespace the key's container joins.
> - **Staging.** `sysctl` stays in `fence_mechanisms` until no fenced shard runs under bwrap. The
>   operator adds `container-docker` after a GH1 rerun shows the attest job carrying it. Shards
>   of one key that disagree are `mixed`, as today.
> - **The validator path set gains the container adapter module.** The digest changes and is
>   recorded per `docs/runbooks/validator-digest-allow-list.md`; allow-listing it is the
>   operator's step.

**2. If the decision is GO, an implementation molecule, in this order:**

1. Fix the spelling everywhere first: section 7's text, and the trust config validator refusing
   a `fence_mechanisms` name that breaks the name rule (a small product change with a test).
2. The container adapter in the port (`ContainerRunner`, `BH_ISOLATION=container`), with the
   contract kit (`tests/harness/isolation_probe.py`) run against it: G13 declared as not
   provided, the four negative controls of Evidence 2 as tests.
3. The front door's outer-fence pass-through, so a recipe's `scripts/isolate` lines run inside
   the container without bwrap and without an unfenced marker.
4. `validate_runner.py fence` and the setup action switched to the container adapter
   explicitly, the bwrap install and the AppArmor sysctl dropped from `validate-setup`, a new
   validator digest; then a GH1 rerun over every fenced key and its shards, and only then the
   operator's allow-list change.
5. For fixture servers inside a fenced key, the sidecar arrangement of Evidence 8 for the
   integration key, coordinated with `bh-b7lqh1`'s container store backend (which starts its
   containers from the tests through the socket and therefore cannot run fenced as it stands).

**3. On the factory, keep the bwrap adapter as the local fence** until the factory runs no
fenced key, unless the decision bead accepts a label sweep for the container adapter's SIGKILL
gap. The two options trade differently against `bh-6kgf7j`: bwrap keeps the home-grown fence
locally and its tmpfs leak still needs a fix of its own (for example a disk `TMPDIR`); the
container adapter takes both leak paths off tmpfs (Evidence 6) but needs a sweep of labelled
containers, the kind of home-grown cleanup that direction moves away from (`bh-b7lqh1`
Recommendation 2 weighs the same question for its Ryuk backstop). This spike measured both
properties, not which the operator prefers.

**If the decision is NO-GO instead**, the cheapest substitute is to keep the bwrap fence on GHA
as it is and take only enabler 1 (the spelling fix), so that a later container adapter is not
blocked by a name no verdict can carry.
