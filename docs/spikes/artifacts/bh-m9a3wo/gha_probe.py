#!/usr/bin/env python3
"""THROWAWAY spike driver (bh-m9a3wo): every experiment of the container-fence spike, in order.

    gha_probe.py <out-dir> [--skip-key]

Runs on a GitHub-hosted runner through ``gha-fence-probe.yaml`` (after ``validate-setup``), or on
any Linux host with Docker and a synced checkout (the factory dry run). It plays the VALIDATOR:
it runs on the bare runner, and everything it puts in a container stands for candidate code.
Writes ``<out-dir>/<experiment>.json`` and prints a one-line summary per experiment. Every
container and volume it starts carries the label ``bh-spike=m9a3wo``; the last step removes all
of them and records what was left. Planted dummy secrets only; their NAMES are reported, never a
value.

Experiments:

* ``e1-facts``      runner, kernel, Docker and Podman facts (``docker info``), the AppArmor sysctl.
* ``e2-checks-*``   the four section 7 checks inside a container, per runtime, and what the
                    product's verdict reader (``fence_from_proof``) makes of the proof.
* ``e3-controls``   the four negative controls: each fence property removed in turn.
* ``e4-contain``    the F1 containment facts inside the container: runtime sockets, ``/run``,
                    capabilities, no-new-privileges, read-only roots, the proof directory and the
                    runner's file-command files, planted secret names, file ownership.
* ``e5-lifetime``   G12 (orphans die with the container), G13 (SIGKILL of the client), G14
                    (SIGTERM teardown), G15 (scratch with read-only trees removed with --rm).
* ``e6-nesting``    bubblewrap inside the container (the candidate's own ``scripts/isolate``).
* ``e7-key``        ``just attest-hq-storage`` in the container (as is, and with the inner front
                    door set to ``none``) against the validator's bwrap fence.
* ``e8-sidecar``    a Dolt server the validator starts in its own ``--network none`` container,
                    reached over loopback by a fenced container that joins its network namespace.
* ``e9-overhead``   start-up cost: container ``true`` against the bwrap fence's ``true``.
* ``e10-names``     the mechanism spelling through the product's readers (``mechanism_names.py``).
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import statistics
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import container_adapter as ca  # noqa: E402

#: ubuntu:24.04, pinned by digest (the runner's own release; amd64 and arm64 manifests).
IMAGE = "ubuntu@sha256:541f4bc68ba6724c7bbf055e3f8e9fd1be134f690a5521a22e7904249ed82f09"
LABEL_FILTER = f"label={ca.LABEL}"
#: Planted dummies. Only their names are ever printed.
PLANTED = {
    # Outside the gate profile's allow-list: must be absent inside.
    "SPIKE_PLANTED_SECRET": "planted-dummy-not-a-secret",
    # Under the allow-list's BH_ prefix and not in unset_env: passes on EVERY adapter (the
    # port's allow-list, unchanged by the runtime).
    "BH_SPIKE_PLANTED_SECRET": "planted-dummy-not-a-secret",
    "GITHUB_TOKEN": "planted-dummy-not-a-token",
    "ACTIONS_RUNTIME_TOKEN": "planted-dummy-not-a-token",
    "BH_HQ_OPERATOR_KEY": "planted-dummy-not-a-key",
}
#: A bound on condition waits (container up, process gone); a hang guard, not a tuning knob.
WAIT_BOUND_S = 60
#: Where the validator's bwrap fence puts its scratch (``validate_runner.py fence --tmpdir``):
#: ``/tmp`` on a runner (disk there), a disk directory on the factory (``/tmp`` is RAM there).
FENCE_TMPDIR = os.environ.get("BH_SPIKE_FENCE_TMPDIR", "/tmp")


def sh(
    *cmd: str,
    env: dict | None = None,
    timeout: float = 600,
    cwd: str | None = None,
    whole: bool = False,
) -> dict:
    started = time.monotonic()
    try:
        done = subprocess.run(
            list(cmd),
            capture_output=True,
            text=True,
            env=env,
            timeout=timeout,
            cwd=cwd,
            check=False,
        )
        rc, out, err = done.returncode, done.stdout, done.stderr
    except subprocess.TimeoutExpired as exc:
        rc, out, err = "timeout", str(exc.stdout or ""), str(exc.stderr or "")
    except OSError as exc:
        rc, out, err = "oserror", "", str(exc)
    if not whole:
        out, err = out[-6000:], err[-3000:]
    return {"rc": rc, "out": out, "err": err, "s": round(time.monotonic() - started, 3)}


def runtimes() -> list[str]:
    found = []
    for runtime in ("docker", "podman"):
        if shutil.which(runtime) and sh(runtime, "info")["rc"] == 0:
            found.append(runtime)
    return found


def wait_for(predicate, bound: float = WAIT_BOUND_S, step: float = 0.25) -> bool:
    deadline = time.monotonic() + bound
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(step)
    return predicate()


def labelled(runtime: str, *, running: bool = False, name: str = "") -> list[str]:
    args = [runtime, "ps", "-q", "--filter", LABEL_FILTER]
    if not running:
        args.insert(2, "-a")
    if name:
        args += ["--filter", f"name={name}"]
    return sh(*args)["out"].split()


def volumes(runtime: str) -> list[str]:
    return sorted(sh(runtime, "volume", "ls", "-q")["out"].split())


class Probe:
    def __init__(self, out: Path, checkout: str) -> None:
        self.out = out
        self.checkout = checkout
        self.port = ca.load_port(Path(checkout) / "scripts")
        self.env = {**os.environ, **PLANTED}
        self.results: dict[str, object] = {}

    def save(self, name: str, document: object) -> None:
        (self.out / f"{name}.json").write_text(
            json.dumps(document, indent=2, sort_keys=True) + "\n"
        )
        self.results[name] = document

    def spec(self, command, env: dict | None = None, proof: str = ""):
        return ca.spec_for(self.port, self.checkout, command, env or self.env, proof)

    def runner(self, runtime: str = "docker", **kw) -> ca.ContainerRunner:
        return ca.ContainerRunner(self.port, runtime, IMAGE, **kw)

    def verdict_fence(self, proof: dict, log_text: str = "") -> dict:
        sys.path.insert(0, os.path.join(self.checkout, "src"))
        from beadhive.bootstrap import remote_validation as rv

        return rv.fence_from_proof(proof, log_text=log_text)

    # ---- e1 ------------------------------------------------------------------------------------

    def e1_facts(self) -> None:
        facts: dict[str, object] = {
            "uname": sh("uname", "-srm")["out"].strip(),
            "image_os": os.environ.get("ImageOS"),
            "image_version": os.environ.get("ImageVersion"),
            "runner_environment": os.environ.get("RUNNER_ENVIRONMENT"),
            "id": sh("id")["out"].strip(),
            "nproc": os.cpu_count(),
            "docker_sock": sh("ls", "-l", "/var/run/docker.sock")["out"].strip(),
            "apparmor_restrict_unprivileged_userns": sh(
                "cat", "/proc/sys/kernel/apparmor_restrict_unprivileged_userns"
            )["out"].strip(),
            "image": IMAGE,
        }
        info = sh("docker", "info", "--format", "{{json .}}", whole=True)
        if info["rc"] == 0:
            d = json.loads(info["out"])
            facts["docker"] = {
                k: d.get(k)
                for k in (
                    "ServerVersion",
                    "SecurityOptions",
                    "CgroupVersion",
                    "CgroupDriver",
                    "DefaultRuntime",
                    "Driver",
                    "DockerRootDir",
                    "InitBinary",
                )
            }
            facts["docker"]["Runtimes"] = sorted((d.get("Runtimes") or {}).keys())
        podman = sh("podman", "info", "--format", "json", whole=True)
        if podman["rc"] == 0:
            d = json.loads(podman["out"])
            host = d.get("host", {})
            facts["podman"] = {
                "version": d.get("version", {}).get("Version"),
                "rootless": host.get("security", {}).get("rootless"),
                "ociRuntime": host.get("ociRuntime", {}).get("name"),
                "cgroupVersion": host.get("cgroupVersion"),
            }
        else:
            facts["podman"] = {"error": (podman["err"] or podman["out"])[-500:]}
        facts["pull"] = sh("docker", "pull", "-q", IMAGE)["rc"]
        self.save("e1-facts", facts)
        print("e1-facts", json.dumps(facts, sort_keys=True), flush=True)

    # ---- e2 / e3 -------------------------------------------------------------------------------

    def e2_checks(self) -> None:
        for runtime in runtimes():
            if runtime == "podman":
                pulled = sh("podman", "pull", "-q", f"docker.io/library/{IMAGE}")
                image = f"docker.io/library/{IMAGE}"
            else:
                pulled, image = {"rc": 0}, IMAGE
            runner = ca.ContainerRunner(self.port, runtime, image)
            proof = runner.prove(self.spec(["true"]))
            stripped = {k: v for k, v in proof.items() if k != "probe_stdout"}
            document = {
                "runtime": runtime,
                "pull_rc": pulled["rc"],
                "proof": stripped,
                "probe_stdout": proof.get("probe_stdout", ""),
                "verdict_fence": self.verdict_fence(stripped),
            }
            self.save(f"e2-checks-{runtime}", document)
            print(
                f"e2-checks-{runtime}", stripped["state"], stripped["checks"], stripped["reasons"]
            )

    def e3_controls(self) -> None:
        rows = []
        for control in sorted(ca.CONTROLS):
            proof = self.runner(controls=frozenset({control})).prove(self.spec(["true"]))
            rows.append(
                {
                    "control": control,
                    "state": proof["state"],
                    "checks": proof["checks"],
                    "reasons": proof["reasons"],
                    "probe_stdout": proof.get("probe_stdout", ""),
                }
            )
            print("e3-controls", control, proof["state"], proof["checks"])
        self.save("e3-controls", rows)

    # ---- e4 ------------------------------------------------------------------------------------

    def e4_contain(self) -> None:
        runner_temp = os.environ.get("RUNNER_TEMP") or str(self.out.parent)
        proof_dir = os.path.join(runner_temp, "bh-validate", "fence")
        os.makedirs(proof_dir, exist_ok=True)
        Path(proof_dir, "fence-proof.json").write_text("{}\n")
        github_env = os.environ.get("GITHUB_ENV", "")
        github_output = os.environ.get("GITHUB_OUTPUT", "")
        script = r"""
uid=$(id -u)
for p in /var/run/docker.sock /run/docker.sock /run/containerd/containerd.sock \
         /run/podman/podman.sock /run/user/$uid/docker.sock /run/user/$uid/podman/podman.sock \
         /run/user/$uid/bus /run/dbus/system_bus_socket /run/systemd/private; do
    if [ -e "$p" ]; then echo "visible $p"; else echo "absent $p"; fi
done
echo "run_sockets=$(find /run /var/run -type s 2>/dev/null | wc -l)"
echo "unix_sockets_in_netns=$(($(wc -l </proc/net/unix) - 1))"
python3 - <<'PY'
import socket
for path in ("/var/run/docker.sock", "/run/docker.sock"):
    s = socket.socket(socket.AF_UNIX)
    try:
        s.connect(path)
        print(f"connect {path}=CONNECTED")
    except OSError as exc:
        print(f"connect {path}=refused:{type(exc).__name__}")
PY
if command -v docker >/dev/null; then
    docker ps >/dev/null 2>&1 && echo "docker_cli=reaches-daemon" || echo "docker_cli=no-daemon"
fi
grep -E '^(Cap(Inh|Prm|Eff|Bnd|Amb)|NoNewPrivs|Seccomp|Seccomp_filters):' /proc/self/status
for d in / /usr /etc /opt /var "$1"; do
    if ( : >"$d/.bh-m9a3wo-w" ) 2>/dev/null; then
        echo "writable $d"; rm -f "$d/.bh-m9a3wo-w"
    else
        echo "readonly-or-absent $d"
    fi
done
for p in "$1" "$2" "$3"; do
    [ -z "$p" ] && continue
    if [ -e "$p" ]; then echo "visible-path $p"; else echo "absent-path $p"; fi
done
sudo -n true >/dev/null 2>&1 && echo "sudo=works" || echo "sudo=refused"
echo "pids_visible=$(ls /proc | grep -c '^[0-9][0-9]*$')"
for n in SPIKE_PLANTED_SECRET BH_SPIKE_PLANTED_SECRET GITHUB_TOKEN ACTIONS_RUNTIME_TOKEN \
         BH_HQ_OPERATOR_KEY; do
    if printenv "$n" >/dev/null; then echo "env $n=PRESENT"; else echo "env $n=absent"; fi
done
: >"$4/.bh-m9a3wo-owner" && echo "checkout_write=ok"
echo "tty=$(tty 2>&1)"
"""
        owner_file = os.path.join(self.checkout, ".bh-m9a3wo-owner")
        runner = self.runner()
        args, cli_env = runner.plan(self.spec(["true"]), "bh-m9a3wo-contain")
        argv = ["docker", *args, IMAGE, "/bin/sh", "-c", script, "contain"]
        argv += [proof_dir, github_env, github_output, self.checkout]
        done = sh(*argv, env=cli_env)
        owner = None
        if os.path.exists(owner_file):
            st = os.stat(owner_file)
            owner = {"uid": st.st_uid, "gid": st.st_gid, "host_uid": os.getuid()}
            os.unlink(owner_file)
        inspect = None
        document = {
            "rc": done["rc"],
            "lines": done["out"].splitlines(),
            "err": done["err"],
            "owner_on_host": owner,
            "inspect": inspect,
        }
        self.save("e4-contain", document)
        print("e4-contain rc", done["rc"])
        for line in done["out"].splitlines():
            print("   ", line)

    def e4b_inspect(self) -> None:
        """What the daemon records for a fenced container: the out-of-band view of the fence."""
        runner = self.runner()
        args, cli_env = runner.plan(self.spec(["true"]), "bh-m9a3wo-inspect")
        args = [a for a in args if a != "--rm"]
        created = sh(
            "docker", *[("create" if a == "run" else a) for a in args], IMAGE, "true", env=cli_env
        )
        got = sh("docker", "inspect", "bh-m9a3wo-inspect", whole=True)
        sh("docker", "rm", "-f", "-v", "bh-m9a3wo-inspect")
        summary = {"create_rc": created["rc"], "create_err": created["err"][-500:]}
        if got["rc"] == 0:
            d = json.loads(got["out"])[0]
            hc = d["HostConfig"]
            summary.update(
                {
                    "NetworkMode": hc.get("NetworkMode"),
                    "ReadonlyRootfs": hc.get("ReadonlyRootfs"),
                    "CapDrop": hc.get("CapDrop"),
                    "CapAdd": hc.get("CapAdd"),
                    "Privileged": hc.get("Privileged"),
                    "SecurityOpt": hc.get("SecurityOpt"),
                    "PidMode": hc.get("PidMode"),
                    "IpcMode": hc.get("IpcMode"),
                    "UsernsMode": hc.get("UsernsMode"),
                    "User": d["Config"].get("User"),
                    "Tmpfs": hc.get("Tmpfs"),
                    "Mounts": [
                        {
                            "Type": m.get("Type"),
                            "Destination": m.get("Destination"),
                            "RW": m.get("RW"),
                        }
                        for m in d.get("Mounts", [])
                    ],
                    "Image": d.get("Image"),
                    "EnvNames": sorted(e.split("=", 1)[0] for e in d["Config"].get("Env") or []),
                }
            )
        self.save("e4b-inspect", summary)
        print(
            "e4b-inspect",
            {
                k: summary.get(k)
                for k in ("NetworkMode", "ReadonlyRootfs", "CapDrop", "Privileged", "User")
            },
        )

    # ---- e5 ------------------------------------------------------------------------------------

    def _adapter(self, *command: str, runtime: str = "docker") -> subprocess.Popen:
        image = IMAGE if runtime == "docker" else f"docker.io/library/{IMAGE}"
        argv = [
            sys.executable,
            str(HERE / "container_adapter.py"),
            self.checkout,
            runtime,
            image,
            "--",
            *command,
        ]
        return subprocess.Popen(
            argv,
            env=self.env,
            start_new_session=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )

    def e5_lifetime(self) -> None:
        document: dict[str, object] = {}
        token = f"bh-m9a3wo-orphan-{os.getpid()}"
        # G12: an orphan in its own session, the command exits at once.
        vols_before = volumes("docker")
        runner = self.runner()
        code = runner.run(
            self.spec(
                [
                    "sh",
                    "-c",
                    "setsid sh -c 'sleep 300; :' "
                    + token
                    + " </dev/null >/dev/null 2>&1 & echo started",
                ]
            )
        )
        left = sh("pgrep", "-f", token)["out"].split()
        document["g12"] = {
            "exit": code,
            "host_processes_with_token": len(left),
            "containers_left": labelled("docker", name=runner.last_container),
        }
        # G15 + leak path 1: a read-only tree in the scratch volume, removed with the container.
        code = runner.run(
            self.spec(
                [
                    "sh",
                    "-c",
                    "mkdir -p $TMPDIR/ro/a/b && echo x >"
                    " $TMPDIR/ro/a/b/f && chmod -R a-w $TMPDIR/ro"
                    " && du -sk $TMPDIR/ro && echo tree-made",
                ]
            )
        )
        document["g15"] = {
            "exit": code,
            "volumes_before": len(vols_before),
            "volumes_after": len(volumes("docker")),
            "host_tmp_bh_hermetic": len(
                list(Path(os.environ.get("TMPDIR", "/tmp")).glob("bh-hermetic-*"))
            ),
        }
        # G13: SIGKILL the client (the adapter and the docker CLI, one process group).
        child = self._adapter("sleep", "300")
        up = wait_for(lambda: bool(labelled("docker", running=True, name="bh-m9a3wo-run-")))
        vols_up = len(volumes("docker"))
        os.killpg(child.pid, signal.SIGKILL)
        child.wait()
        after_kill = labelled("docker", running=True, name="bh-m9a3wo-run-")
        waited = sh("timeout", "20", "docker", "wait", *after_kill) if after_kill else {"rc": None}
        still = labelled("docker", running=True, name="bh-m9a3wo-run-")
        document["g13"] = {
            "container_came_up": up,
            "running_right_after_sigkill": len(after_kill),
            "docker_wait_20s_rc": waited["rc"],  # 124 = still running 20 s later
            "running_after_20s": len(still),
            "volumes_while_running": vols_up,
        }
        for cid in labelled("docker", name="bh-m9a3wo-run-"):
            sh("docker", "rm", "-f", "-v", cid)
        document["g13"]["volumes_after_rm_f_v"] = len(volumes("docker"))
        # G14: SIGTERM the adapter; its handler removes the container, then dies by the signal.
        child = self._adapter("sleep", "300")
        up = wait_for(lambda: bool(labelled("docker", running=True, name="bh-m9a3wo-run-")))
        os.kill(child.pid, signal.SIGTERM)
        try:
            rc = child.wait(timeout=WAIT_BOUND_S)
        except subprocess.TimeoutExpired:
            os.killpg(child.pid, signal.SIGKILL)
            rc = "timeout"
        document["g14"] = {
            "container_came_up": up,
            "adapter_exit": rc,
            "containers_left": len(labelled("docker", name="bh-m9a3wo-run-")),
            "volumes_after": len(volumes("docker")),
        }
        self.save("e5-lifetime", document)
        print("e5-lifetime", json.dumps(document, sort_keys=True))

    def e5p_lifetime_podman(self) -> None:
        """G12 and G13 under rootless podman (no daemon: conmon supervises the container)."""
        if "podman" not in runtimes():
            self.save("e5p-lifetime-podman", {"skipped": "no podman"})
            return
        image = f"docker.io/library/{IMAGE}"
        runner = ca.ContainerRunner(self.port, "podman", image)
        token = f"bh-m9a3wo-porphan-{os.getpid()}"
        orphan = f"setsid sh -c 'sleep 300; :' {token} </dev/null >/dev/null 2>&1 & echo started"
        code = runner.run(self.spec(["sh", "-c", orphan]))
        left = sh("pgrep", "-f", token)["out"].split()
        document: dict[str, object] = {
            "g12": {
                "exit": code,
                "host_processes_with_token": len(left),
                "containers_left": labelled("podman", name=runner.last_container),
            },
        }
        child = self._adapter("sleep", "300", runtime="podman")
        up = wait_for(lambda: bool(labelled("podman", running=True, name="bh-m9a3wo-run-")))
        os.killpg(child.pid, signal.SIGKILL)
        child.wait()
        after = labelled("podman", running=True, name="bh-m9a3wo-run-")
        waited = sh("timeout", "20", "podman", "wait", *after) if after else {"rc": None}
        document["g13"] = {
            "container_came_up": up,
            "running_right_after_sigkill": len(after),
            "podman_wait_20s_rc": waited["rc"],
            "running_after_20s": len(labelled("podman", running=True, name="bh-m9a3wo-run-")),
        }
        for cid in labelled("podman", name="bh-m9a3wo-run-"):
            sh("podman", "rm", "-f", "-v", cid)
        self.save("e5p-lifetime-podman", document)
        print("e5p-lifetime-podman", json.dumps(document, sort_keys=True))

    # ---- e6 ------------------------------------------------------------------------------------

    def e6_nesting(self) -> None:
        rows = []
        bwrap = shutil.which("bwrap") or "/usr/bin/bwrap"
        for runtime in runtimes():
            image = IMAGE if runtime == "docker" else f"docker.io/library/{IMAGE}"
            runner = ca.ContainerRunner(self.port, runtime, image)
            args, cli_env = runner.plan(self.spec(["true"]), f"bh-m9a3wo-nest-{runtime}")
            done = sh(
                runtime,
                *args,
                image,
                bwrap,
                "--ro-bind",
                "/",
                "/",
                "--dev",
                "/dev",
                "--proc",
                "/proc",
                "--unshare-all",
                "--die-with-parent",
                "true",
                env=cli_env,
            )
            front = sh(
                runtime,
                *args,
                image,
                "./scripts/isolate",
                "--profile",
                "gate",
                "--",
                "true",
                env=cli_env,
            )
            rows.append(
                {
                    "runtime": runtime,
                    "bwrap": bwrap,
                    "nested_bwrap_rc": done["rc"],
                    "nested_bwrap_err": done["err"][-400:],
                    "front_door_rc": front["rc"],
                    "front_door_err": front["err"][-600:],
                }
            )
            print(
                "e6-nesting",
                runtime,
                done["rc"],
                done["err"][-200:].strip(),
                "| front door",
                front["rc"],
            )
        self.save("e6-nesting", rows)

    # ---- e7 ------------------------------------------------------------------------------------

    def e7_key(self) -> None:
        rows = []
        reports = self.out / "e7-reports"
        for label, extra in (
            ("container-as-is", {}),
            ("container-inner-none", {"BH_ISOLATION": "none"}),
        ):
            if reports.exists():
                shutil.rmtree(reports)
            reports.mkdir()
            env = {**self.env, **extra, "BH_TEST_REPORT_DIR": str(reports)}
            proof_path = str(self.out / f"e7-{label}-proof.json")
            log_path = self.out / f"e7-{label}.log"
            runner = self.runner()
            started = time.monotonic()
            with log_path.open("w") as log:
                argv_spec = self.spec(["just", "attest-hq-storage"], env=env, proof=proof_path)
                args, cli_env = runner.plan(argv_spec, f"bh-m9a3wo-key-{label}")
                runner.port.record_fence_proof(
                    proof_path,
                    {k: v for k, v in runner.prove(argv_spec).items() if k != "probe_stdout"},
                )
                rc = subprocess.run(
                    ["docker", *args, IMAGE, "just", "attest-hq-storage"],
                    env=cli_env,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    check=False,
                ).returncode
            wall = round(time.monotonic() - started, 1)
            text = log_path.read_text(errors="replace")
            proof = json.loads(Path(proof_path).read_text())
            rows.append(
                {
                    "label": label,
                    "rc": rc,
                    "wall_s": wall,
                    "junit_files": sorted(p.name for p in reports.glob("*.xml")),
                    "log_tail": text[-2500:],
                    "unfenced_marker_in_log": [
                        m for m in ("running UNFENCED", "hermetic: DISABLED") if m in text
                    ],
                    "proof_state": proof.get("state"),
                    "verdict_fence": self.verdict_fence(proof, log_text=text),
                }
            )
            print(
                "e7-key",
                label,
                "rc",
                rc,
                "wall",
                wall,
                "verdict",
                rows[-1]["verdict_fence"]["state"],
                rows[-1]["unfenced_marker_in_log"],
            )
        # Baseline: the validator's own bwrap fence, as validate-dispatch.yml runs the key.
        if reports.exists():
            shutil.rmtree(reports)
        reports.mkdir()
        env = {**self.env, "BH_TEST_REPORT_DIR": str(reports)}
        proof_path = self.out / "e7-bwrap-proof.json"
        log_path = self.out / "e7-bwrap.log"
        started = time.monotonic()
        with log_path.open("w") as log:
            rc = subprocess.run(
                [
                    sys.executable,
                    "-I",
                    os.path.join(self.checkout, "scripts/validate_runner.py"),
                    "fence",
                    "--checkout",
                    self.checkout,
                    "--proof",
                    str(proof_path),
                    "--tmpdir",
                    FENCE_TMPDIR,
                    "--",
                    "just",
                    "attest-hq-storage",
                ],
                env=env,
                stdout=log,
                stderr=subprocess.STDOUT,
                cwd=self.checkout,
                check=False,
            ).returncode
        wall = round(time.monotonic() - started, 1)
        text = log_path.read_text(errors="replace")
        proof = json.loads(proof_path.read_text()) if proof_path.exists() else {}
        rows.append(
            {
                "label": "bwrap-validator-fence",
                "rc": rc,
                "wall_s": wall,
                "junit_files": sorted(p.name for p in reports.glob("*.xml")),
                "log_tail": text[-2500:],
                "proof_state": proof.get("state"),
                "proof_mechanism": proof.get("mechanism"),
                "verdict_fence": self.verdict_fence(proof, log_text=text),
            }
        )
        print("e7-key bwrap rc", rc, "wall", wall, "verdict", rows[-1]["verdict_fence"]["state"])
        shutil.rmtree(reports, ignore_errors=True)
        self.save("e7-key", rows)

    # ---- e8 ------------------------------------------------------------------------------------

    def e8_sidecar(self) -> None:
        dolt = shutil.which("dolt")
        document: dict[str, object] = {"dolt": dolt}
        if not dolt:
            self.save("e8-sidecar", document)
            return
        side = "bh-m9a3wo-sidecar"
        uid, gid = os.getuid(), os.getgid()
        mounts = []
        for root in ca.HOST_RO_ROOTS:
            if os.path.isdir(root):
                mounts += ["--mount", f"type=bind,src={root},dst={root},readonly"]
        home = os.environ.get("HOME", "/tmp")
        for rel in (".local/bin", ".nix-profile"):
            path = os.path.join(home, rel)
            if os.path.exists(path):
                mounts += ["--mount", f"type=bind,src={path},dst={path},readonly"]
        for path in ca.HOST_RO_ETC:
            if os.path.exists(path):
                mounts += ["--mount", f"type=bind,src={os.path.realpath(path)},dst={path},readonly"]
        real = os.path.realpath(dolt)
        mounts += ["--mount", f"type=bind,src={real},dst=/bh-spike/dolt,readonly"]
        dolt = "/bh-spike/dolt"
        started = sh(
            "docker",
            "run",
            "-d",
            "--name",
            side,
            "--label",
            ca.LABEL,
            "--network",
            "none",
            "--read-only",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--user",
            f"{uid}:{gid}",
            "--mount",
            "type=volume,dst=/tmp",
            "-e",
            "HOME=/tmp",
            *mounts,
            IMAGE,
            "sh",
            "-c",
            f"mkdir -p /tmp/db && cd /tmp/db && {dolt} init --name spike --email "
            f"spike@example.invalid >/dev/null && exec {dolt} sql-server --host 127.0.0.1 "
            "--port 3307",
        )
        document["sidecar_start_rc"] = started["rc"]
        document["sidecar_start_err"] = started["err"][-400:]
        runner = self.runner(extra_args=())
        spec = self.spec(["true"])
        args, cli_env = runner.plan(spec, "bh-m9a3wo-joined")
        joined = []
        skip = False
        for a in args:  # swap --network none for the sidecar's namespace
            if skip:
                joined.append(f"container:{side}")
                skip = False
                continue
            joined.append(a)
            skip = a == "--network"
        greet = r"""
import socket, time
deadline = time.monotonic() + 60
while True:
    s = socket.socket()
    try:
        s.connect(("127.0.0.1", 3307))
        s.settimeout(30)
        data = b""
        while len(data) < 40:
            chunk = s.recv(128)
            if not chunk:
                break
            data += chunk
        print("greeting_bytes", len(data), "protocol", data[4] if len(data) > 4 else None,
              "version", data[5:30].split(b"\0")[0].decode(errors="replace"))
        break
    except OSError as exc:
        if time.monotonic() > deadline:
            print("connect_failed", type(exc).__name__)
            break
        time.sleep(0.25)
    finally:
        s.close()
"""
        # The four checks inside the joined namespace, by the port's own probe script.
        token = os.urandom(8).hex()
        marker = os.path.join(os.environ["HOME"], f".bh-fence-proof-{token}")
        Path(marker).write_text("planted outside the fence\n")
        try:
            probe = sh(
                "docker",
                *joined,
                IMAGE,
                "/bin/sh",
                "-c",
                self.port._FENCE_PROBE_SCRIPT,
                "fence-proof",
                token,
                marker,
                *runner._git_dirs(self.checkout),
                env=cli_env,
            )
        finally:
            os.unlink(marker)
        talk = sh(
            "docker",
            *[a if a != "bh-m9a3wo-joined" else "bh-m9a3wo-joined2" for a in joined],
            IMAGE,
            "python3",
            "-c",
            greet,
            env=cli_env,
        )
        document.update(
            {
                "probe_rc": probe["rc"],
                "checks": self.port.parse_probe_output(probe["out"]),
                "probe_err": probe["err"][-400:],
                "greeting": talk["out"].strip(),
                "greeting_err": talk["err"][-400:],
                "sidecar_logs": sh("docker", "logs", "--tail", "5", side)["err"][-600:],
            }
        )
        sh("docker", "rm", "-f", "-v", side)
        self.save("e8-sidecar", document)
        print("e8-sidecar", document["checks"], document["greeting"])

    # ---- e9 ------------------------------------------------------------------------------------

    def e9_overhead(self, n: int = 5) -> None:
        bare, adapter, bwrap = [], [], []
        runner = self.runner()
        for _ in range(n):
            t = time.monotonic()
            sh("docker", "run", "--rm", "--network", "none", IMAGE, "true")
            bare.append(time.monotonic() - t)
            t = time.monotonic()
            runner.run(self.spec(["true"]))
            adapter.append(time.monotonic() - t)
            t = time.monotonic()
            sh(
                sys.executable,
                "-I",
                os.path.join(self.checkout, "scripts/validate_runner.py"),
                "fence",
                "--checkout",
                self.checkout,
                "--tmpdir",
                FENCE_TMPDIR,
                "--",
                "true",
                env=self.env,
                cwd=self.checkout,
            )
            bwrap.append(time.monotonic() - t)
        document = {
            "n": n,
            "docker_run_true_median_s": round(statistics.median(bare), 3),
            "adapter_true_median_s": round(statistics.median(adapter), 3),
            "validator_bwrap_true_median_s": round(statistics.median(bwrap), 3),
            "raw": {"bare": bare, "adapter": adapter, "bwrap": bwrap},
        }
        self.save("e9-overhead", document)
        print("e9-overhead", {k: v for k, v in document.items() if k != "raw"})

    # ---- e10 -----------------------------------------------------------------------------------

    def e10_names(self) -> None:
        python = os.path.join(self.checkout, ".venv/bin/python")
        done = sh(
            python,
            str(HERE / "mechanism_names.py"),
            self.checkout,
            env={**os.environ, "PYTHONPATH": os.path.join(self.checkout, "src")},
        )
        rows = [json.loads(line) for line in done["out"].splitlines() if line.startswith("{")]
        self.save("e10-names", {"rc": done["rc"], "rows": rows, "err": done["err"][-800:]})
        for row in rows:
            print("e10-names", json.dumps(row, sort_keys=True))

    # ---- cleanup -------------------------------------------------------------------------------

    def cleanup(self) -> None:
        left = {}
        for runtime in runtimes():
            ids = labelled(runtime)
            for cid in ids:
                sh(runtime, "rm", "-f", "-v", cid)
            left[runtime] = {"removed": len(ids), "left": len(labelled(runtime))}
        self.save("cleanup", left)
        print("cleanup", left)


def main(argv: list[str]) -> int:
    out = Path(argv[0]).resolve()
    out.mkdir(parents=True, exist_ok=True)
    skip_key = "--skip-key" in argv
    only = [a.removeprefix("--only=") for a in argv if a.startswith("--only=")]
    probe = Probe(out, os.environ.get("GITHUB_WORKSPACE") or os.getcwd())
    steps = [
        ("e1", probe.e1_facts),
        ("e2", probe.e2_checks),
        ("e3", probe.e3_controls),
        ("e4", probe.e4_contain),
        ("e4b", probe.e4b_inspect),
        ("e5", probe.e5_lifetime),
        ("e5p", probe.e5p_lifetime_podman),
        ("e6", probe.e6_nesting),
        ("e7", probe.e7_key),
        ("e8", probe.e8_sidecar),
        ("e9", probe.e9_overhead),
        ("e10", probe.e10_names),
    ]
    try:
        for name, step in steps:
            if only and name not in only:
                continue
            if skip_key and name == "e7":
                continue
            try:
                step()
            except Exception as exc:  # noqa: BLE001 - record and go on: a spike driver
                probe.save(f"{name}-error", {"error": f"{type(exc).__name__}: {exc}"})
                print(f"{name} ERROR {type(exc).__name__}: {exc}", flush=True)
            sys.stdout.flush()
    finally:
        probe.cleanup()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
