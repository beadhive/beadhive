#!/usr/bin/env python3
"""THROWAWAY spike prototype (bh-m9a3wo): a container adapter on the isolation-runner port.

Not product code. It is never imported by ``scripts/isolate`` or ``scripts/validate_runner.py``;
the spike's probe (``gha_probe.py``) loads it by file path. It answers one question: can a
container hold the trust ADR's four section 7 checks (``flag``, ``home_hidden``,
``git_readonly``, ``network_closed``) when the port's own probe script runs inside a container
built from the very arguments the command runs under?

It reuses the port (``scripts/isolation.py``, loaded by path from a checkout the caller names)
for everything that is runtime-agnostic: the profile and its environment allow-list, the fence
variables, the fence marker, the POSIX probe script, the probe parser and the proof document.
Only the argv differs from ``BwrapRunner``: ``docker run`` (or ``podman run``) flags instead of
bubblewrap flags.

Guarantee by guarantee (bwrap, then the container):

* G1: ``--ro-bind / /``; the image root ``--read-only``, plus read-only binds of the host's
  ``/usr``, ``/opt``, ``/nix`` and a few ``/etc`` files (the toolchain the key runs).
* G2: ``--bind <checkout>``; a writable bind mount of the checkout at the same path.
* G3/G4: read-only ``.git``, ``.beads`` and a linked worktree's common dir; the same paths as
  ``readonly`` bind mounts.
* G5: ``--tmpfs $HOME``; ``--tmpfs $HOME`` owned by the caller's uid.
* G6/G7/G10: the read-only toolchain re-binds, the writable uv cache and report dir; the same.
* G8/G9: ``--tmpfs /tmp`` plus a host scratch dir under TMPDIR; an ANONYMOUS VOLUME at ``/tmp``
  (disk-backed, removed with the container by the daemon), TMPDIR and XDG_RUNTIME_DIR on it.
* G11: ``--unshare-all`` (loopback only); ``--network none`` (loopback only).
* G12: a PID namespace plus the subreaper handshake; the container's PID namespace, whose pid 1
  exiting kills what is left.
* G13: ``--die-with-parent``; NOT HELD: the container outlives a SIGKILLed client (the probe's
  lifetime experiment, e5).
* G14: process-group teardown; on INT/TERM/HUP the adapter removes the container (``rm -f``),
  then dies by the signal.
* G15: the scratch removed once; ``--rm`` removes the container and its volume.
* G16: the exit status passes through; ``docker run`` returns the command's status.
* G17: the port's allow-list; the same list, values passed by NAME (``-e NAME``), never in argv.
* G21: fresh ``/dev``, ``/proc``, IPC and UTS; the container's own namespaces.
* F1 (bh-08gx1e, bh-jye5h0): a private ``/run``, masked runtime sockets and ``--new-session``;
  the image's own ``/run`` (no host socket is mounted), no TTY (no ``-t``), every capability
  dropped, ``no-new-privileges``.

``controls`` turns ONE fence property off, for the negative controls that show each check can
fail: ``no-marker``, ``share-home``, ``git-writable``, ``network-bridge``.
"""

from __future__ import annotations

import importlib.util
import os
import secrets
import signal
import subprocess
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

#: The host roots bound read-only into the container when they exist: the toolchain the key runs.
HOST_RO_ROOTS = ("/usr", "/opt", "/nix")
#: Host ``/etc`` entries the host's binaries read (the loader cache, Debian alternatives, user
#: names, CA bundles). The image keeps its own ``/etc`` otherwise.
HOST_RO_ETC = (
    "/etc/ld.so.cache",
    "/etc/ld.so.conf",
    "/etc/ld.so.conf.d",
    "/etc/alternatives",
    "/etc/passwd",
    "/etc/group",
    "/etc/nsswitch.conf",
    "/etc/ssl",
    "/etc/ca-certificates",
)
#: Where the scratch volume is mounted inside the container (TMPDIR and XDG_RUNTIME_DIR).
SCRATCH_DIR = "/tmp"
CONTROLS = frozenset({"no-marker", "share-home", "git-writable", "network-bridge"})
#: The spike's label on every container and volume it starts, for the cleanup sweep.
LABEL = "bh-spike=m9a3wo"
_SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)


def load_port(scripts_dir: Path):
    """``scripts/isolation.py`` of the named checkout, loaded by file path (as the validator
    does), registered under its own name so no other copy is consulted."""
    path = scripts_dir / "isolation.py"
    spec = importlib.util.spec_from_file_location("bh_spike_isolation", path)
    if spec is None or spec.loader is None:
        raise SystemExit(f"no isolation port at {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@dataclass
class ContainerRunner:
    """The prototype adapter. ``runtime`` is ``docker`` or ``podman`` (the CLI on PATH)."""

    port: object
    runtime: str
    image: str
    mechanism_spelling: str = "container-{runtime}"
    controls: frozenset[str] = frozenset()
    extra_args: tuple[str, ...] = ()
    #: ``--init`` (tini as the container's pid 1). Off by default: Docker injects its init at
    #: ``/sbin/docker-init``, which is ``/usr/sbin`` in the image, and the host ``/usr`` bind
    #: shadows it ("stat /sbin/docker-init: no such file or directory"). The command is pid 1.
    init: bool = False
    name: str = "container"
    last_container: str = field(default="", init=False)

    @property
    def mechanism(self) -> str:
        return self.mechanism_spelling.format(runtime=self.runtime)

    def capabilities(self) -> frozenset[str]:
        held = set(self.port.BWRAP_GUARANTEES) - {"G13"}
        return frozenset(held)

    # ---- argv ----------------------------------------------------------------------------------

    def _mount(self, src: str, dst: str | None = None, *, readonly: bool) -> list[str]:
        spec = f"type=bind,src={src},dst={dst or src}"
        return ["--mount", spec + (",readonly" if readonly else "")]

    def _git_dirs(self, checkout: str) -> list[str]:
        dotgit = os.path.join(checkout, ".git")
        if os.path.isdir(dotgit):
            return [dotgit]
        if os.path.isfile(dotgit):
            done = subprocess.run(
                ["git", "-C", checkout, "rev-parse", "--git-common-dir"],
                capture_output=True,
                text=True,
                check=False,
            )
            common = done.stdout.strip()
            if common and not common.startswith("/"):
                common = os.path.join(checkout, common)
            if common and os.path.isdir(common):
                return [os.path.realpath(common)]
        return []

    def plan(self, spec, container: str) -> tuple[list[str], dict[str, str]]:
        """(``run`` arguments up to the image, the CLI's environment)."""
        env = dict(spec.env)
        home = env.get("HOME", "")
        if not home:
            raise self.port.IsolationUnavailable("HOME is not set")
        repo = spec.checkout
        uid, gid = os.getuid(), os.getgid()
        inner = {**env, "TMPDIR": SCRATCH_DIR, "XDG_RUNTIME_DIR": SCRATCH_DIR, "HOME": home}
        if "no-marker" not in self.controls:
            inner[self.port.FENCE_MARKER[0]] = self.port.FENCE_MARKER[1]
        args = [
            "run",
            "--rm",
            "--name",
            container,
            "--label",
            LABEL,
            "--read-only",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--network",
            "bridge" if "network-bridge" in self.controls else "none",
            "--workdir",
            repo,
            "--mount",
            f"type=volume,dst={SCRATCH_DIR}",
        ]
        if self.runtime == "podman":
            args += ["--userns=keep-id"]
        else:
            args += ["--user", f"{uid}:{gid}"]
        if self.init:
            args += ["--init"]
        for root in HOST_RO_ROOTS:
            if os.path.isdir(root):
                args += self._mount(root, readonly=True)
        for path in HOST_RO_ETC:
            if os.path.exists(path):
                args += self._mount(os.path.realpath(path), path, readonly=True)
        if "share-home" in self.controls:
            args += self._mount(home, readonly=False)
        elif self.runtime == "podman":
            # podman's --tmpfs refuses uid=/gid= ("unknown mount option", GHA run 51168300686);
            # with keep-id the tmpfs root is not the caller's, so it is world-writable + sticky.
            args += ["--tmpfs", f"{home}:rw,mode=1777"]
        else:
            args += ["--tmpfs", f"{home}:rw,uid={uid},gid={gid},mode=0700"]
        args += self._mount(repo, readonly=False)
        writable_git = "git-writable" in self.controls
        if not writable_git:
            for state in spec.profile.readonly_checkout_state:
                path = os.path.join(repo, state)
                if os.path.exists(path):
                    args += self._mount(path, readonly=True)
        for common in self._git_dirs(repo):
            if not common.startswith(repo.rstrip("/") + "/"):
                args += self._mount(common, readonly=not writable_git)
        reports = env.get("BH_TEST_REPORT_DIR", "")
        if reports and os.path.isdir(reports):
            args += self._mount(os.path.realpath(reports), readonly=False)
        if "share-home" not in self.controls:
            for rel in spec.profile.toolchain_home_dirs:
                path = os.path.join(home, rel)
                if os.path.exists(path):
                    args += self._mount(path, readonly=True)
            for path in (env.get("RUSTUP_HOME") or f"{home}/.rustup", f"{home}/.cargo/bin"):
                if os.path.isdir(path):
                    args += self._mount(path, readonly=True)
            uv_cache = env.get("UV_CACHE_DIR") or f"{home}/.cache/uv"
            if os.path.isdir(uv_cache):
                args += self._mount(uv_cache, readonly=False)
        # Values by NAME only: the CLI reads each from its own environment.
        for name in sorted(inner):
            args += ["-e", name]
        args += list(self.extra_args)
        cli_env = dict(inner)
        # The CLI itself needs to find its daemon and config; nothing of it reaches the container.
        for name in ("DOCKER_HOST", "DOCKER_CONFIG", "CONTAINER_HOST", "XDG_RUNTIME_DIR_HOST"):
            if name in os.environ:
                cli_env.setdefault(name, os.environ[name])
        if self.runtime == "podman":
            # Rootless podman finds its own runtime dir through XDG_RUNTIME_DIR; give the CLI the
            # host's, never the container's.
            cli_env["XDG_RUNTIME_DIR"] = os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{uid}")
        return args, cli_env

    # ---- the proof -----------------------------------------------------------------------------

    def prove(self, spec) -> dict:
        port = self.port
        token = secrets.token_hex(8)
        reasons: list[str] = []
        home_marker = os.path.join(spec.env["HOME"], f".bh-fence-proof-{token}")
        try:
            with open(home_marker, "x", encoding="utf-8") as handle:
                handle.write("planted outside the fence\n")
        except OSError as exc:
            reasons.append(f"cannot plant the home marker: {exc.strerror or exc}")
            home_marker = ""
        container = f"bh-m9a3wo-proof-{token}"
        try:
            args, cli_env = self.plan(spec, container)
            argv = [self.runtime, *args, self.image, "/bin/sh", "-c", port._FENCE_PROBE_SCRIPT]
            argv += ["fence-proof", token, home_marker, *self._git_dirs(spec.checkout)]
            done = subprocess.run(
                argv,
                env=cli_env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=port.FENCE_PROBE_TIMEOUT_SECONDS * 3,
                check=False,
            )
            status, stdout, stderr = done.returncode, done.stdout, done.stderr
        except subprocess.TimeoutExpired:
            status, stdout, stderr = -1, "", "timeout"
        finally:
            if home_marker:
                try:
                    os.unlink(home_marker)
                except OSError:
                    pass
        checks = port.parse_probe_output(stdout)
        if status != 0:
            reasons.append(f"the fence probe exited {status}: {stderr.strip()[-400:]}")
            checks = {}
        proof = port.fence_proof(self.name, self.mechanism, checks, reasons)
        proof["probe_stdout"] = stdout
        return proof

    # ---- run -----------------------------------------------------------------------------------

    def run(self, spec) -> int:
        container = f"bh-m9a3wo-run-{secrets.token_hex(6)}"
        self.last_container = container
        if spec.proof:
            self.port.record_fence_proof(spec.proof, self.prove(spec))
        args, cli_env = self.plan(spec, container)
        argv = [self.runtime, *args, self.image, *spec.command]

        def teardown(signum: int, _frame: object) -> None:
            for s in _SIGNALS:
                signal.signal(s, signal.SIG_IGN)
            subprocess.run(
                [self.runtime, "rm", "-f", "-v", container],
                env=cli_env,
                capture_output=True,
                check=False,
            )
            signal.signal(signum, signal.SIG_DFL)
            os.kill(os.getpid(), signum)

        for s in _SIGNALS:
            signal.signal(s, teardown)
        child = subprocess.Popen(argv, env=cli_env, stdin=subprocess.DEVNULL)
        return child.wait()


def spec_for(port, checkout: str, command: Sequence[str], env: Mapping[str, str], proof: str = ""):
    """An ``IsolationSpec`` exactly as the front door builds one, under the ``gate`` profile."""
    profile = port.profile_named(os.path.join(checkout, port.PROFILES_FILE), "gate")
    filtered = port.apply_env_policy(profile, env)
    filtered.pop(port.FENCE_PROOF_ENV, None)
    return port.IsolationSpec(tuple(command), checkout, profile, filtered, "", proof)


def main(argv: Sequence[str]) -> int:
    """``container_adapter.py <checkout> <runtime> <image> [--proof FILE] -- cmd...``"""
    checkout, runtime, image, *rest = argv
    proof = ""
    if rest[:1] == ["--proof"]:
        proof, rest = rest[1], rest[2:]
    if rest[:1] == ["--"]:
        rest = rest[1:]
    port = load_port(Path(checkout) / "scripts")
    runner = ContainerRunner(port, runtime, image)
    return runner.run(spec_for(port, checkout, rest, os.environ, proof))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
