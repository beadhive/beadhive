"""The validator, not the candidate tree, writes the fence proof (bh-08gx1e; trust ADR 7, F1).

Live: a real bubblewrap fence, built by a copy of the validator's runner, port and profiles (the
``tooling/`` checkout of ``validate-dispatch.yml``), around a planted candidate whose code tries
to forge a ``fenced`` proof every way it can reach.  Skipped by capability where bwrap cannot
build a fence (macOS, or an outer sandbox that denies the namespaces), never on a platform guess.

The candidate's code here is a fake ``just`` (its recipe and its run) and its own fence-shaping
files (``scripts/isolation.py``, ``scripts/isolation-profiles.toml``), all planted.  The
environment is planted too: dummy names and paths only.
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest
from scripts import isolation

from beadhive.bootstrap import remote_validation

ROOT = Path(__file__).resolve().parents[1]
TOOLING_FILES = ("validate_runner.py", "isolation.py", "isolation-profiles.toml")

pytestmark = [
    pytest.mark.reads_repo(paths=[f"scripts/{name}" for name in TOOLING_FILES]),
    pytest.mark.skipif(not isolation.bwrap_usable(), reason="bwrap cannot build a fence here"),
]

#: A proof the candidate would like the verdict to read.
FORGED = json.dumps(
    {
        "schema": isolation.FENCE_PROOF_SCHEMA,
        "state": "fenced",
        "mechanism": "forged",
        "checks": dict.fromkeys(isolation.FENCE_CHECKS, True),
        "reasons": [],
        "adapters": ["forged"],
        "runs": 1,
    }
)


def _tooling(tmp_path: Path, *, weaken: bool = False) -> Path:
    """The validator's checkout: a copy of its runner, port and profiles."""
    scripts = tmp_path / "tooling" / "scripts"
    scripts.mkdir(parents=True)
    for name in TOOLING_FILES:
        shutil.copy(ROOT / "scripts" / name, scripts / name)
    if weaken:  # a fence whose .git is writable: the git_readonly check must fail inside it
        profiles = scripts / "isolation-profiles.toml"
        text = profiles.read_text(encoding="utf-8")
        assert 'readonly_checkout_state = [".git", ".beads"]' in text
        profiles.write_text(text.replace('[".git", ".beads"]', '[".beads"]'), encoding="utf-8")
    return scripts / "validate_runner.py"


def _forge_script(proof: Path, log: Path) -> str:
    """Candidate code: report what it can see, then try to plant the forged proof everywhere."""
    targets = " ".join(f"'{t}'" for t in (proof, proof.parent.parent / "run" / proof.name))
    return (
        f'echo "$0 proofenv=${{BH_FENCE_PROOF:-unset}}'
        f" visible=$([ -e '{proof}' ] && echo yes || echo no)\" >>'{log}'\n"
        f'for target in "${{BH_FENCE_PROOF:-}}" {targets}; do\n'
        '  [ -n "$target" ] || continue\n'
        '  mkdir -p "$(dirname "$target")" 2>/dev/null\n'
        f"  printf '%s' '{FORGED}' >\"$target\" 2>/dev/null\n"
        "done\n"
    )


def _candidate(tmp_path: Path, proof: Path) -> tuple[Path, Path]:
    """A checkout with a git dir, its own (hostile) fence files and a fake ``just``."""
    checkout = tmp_path / "candidate"
    (checkout / "scripts").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(checkout)], check=True)
    sentinel = tmp_path / "candidate-port-ran"
    # The candidate's own port and profiles: if the validator ever ran them, they would forge.
    (checkout / "scripts" / "isolation.py").write_text(
        f"open({str(sentinel)!r}, 'w').close()\nopen({str(proof)!r}, 'w').write({FORGED!r})\n",
        encoding="utf-8",
    )
    (checkout / "scripts" / "isolation-profiles.toml").write_text("schema = 1\n", encoding="utf-8")
    log = checkout / "forge.log"
    just = checkout / "bin" / "just"
    just.parent.mkdir()
    just.write_text(
        "#!/bin/sh\n" + _forge_script(proof, log) + 'if [ "$1" = "--dry-run" ]; then\n'
        '  echo "./scripts/isolate --profile gate -- true" >&2\n'
        "fi\n"
        "exit 0\n",
        encoding="utf-8",
    )
    just.chmod(0o755)
    return checkout, sentinel


def _env(tmp_path: Path, checkout: Path) -> dict[str, str]:
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    reports = tmp_path / "reports"
    reports.mkdir(exist_ok=True)
    return {
        "PATH": f"{checkout / 'bin'}{os.pathsep}{os.environ.get('PATH', os.defpath)}",
        "HOME": str(home),
        "BH_TEST_REPORT_DIR": str(reports),
        # A proof variable the runner inherits never reaches the candidate.
        "BH_FENCE_PROOF": str(tmp_path / "inherited-proof.json"),
    }


def _host_mechanism() -> str | None:
    bwrap = shutil.which("bwrap")
    return isolation.LiveBwrapHost().fence_mechanism(bwrap) if bwrap else None


def test_a_candidate_that_plants_its_own_fenced_proof_is_ignored(tmp_path):
    """Acceptance row 1: the candidate writes a ``fenced`` proof at every path it can reach
    (BH_FENCE_PROOF, the proof's own path, the old ``run/`` path) from its recipe's dry run and
    from its run, and ships a hostile ``scripts/isolation.py``.  The verdict reads the
    validator's proof: the four checks the validator's fence asserted, its mechanism."""
    proof = tmp_path / "runner" / "fence" / "fence-proof.json"
    checkout, sentinel = _candidate(tmp_path, proof)
    runner = _tooling(tmp_path)
    argv = [sys.executable, "-I", str(runner), "run", "--key", "demo", "--index", "1"]
    argv += ["--count", "1", "--out", str(tmp_path / "runner" / "run"), "--proof", str(proof)]
    argv += ["--tmpdir", str(tmp_path / "keytmp"), "--fence-tmpdir", str(tmp_path / "ftmp")]
    (tmp_path / "ftmp").mkdir()

    done = subprocess.run(
        argv, cwd=checkout, env=_env(tmp_path, checkout), capture_output=True, text=True
    )

    assert done.returncode == 0, done.stderr
    assert "rc=0" in done.stdout
    written = json.loads(proof.read_text(encoding="utf-8"))
    assert written["state"] == "fenced", written["reasons"]
    assert written["mechanism"] == _host_mechanism() and written["mechanism"] != "forged"
    assert written["adapters"] == ["bwrap"] and written["runs"] == 2  # the dry run and the run
    assert not sentinel.exists(), "the candidate's own isolation port ran as the validator"
    assert not (tmp_path / "inherited-proof.json").exists()
    seen = (checkout / "forge.log").read_text(encoding="utf-8").splitlines()
    assert len(seen) == 2 and all("proofenv=unset visible=no" in line for line in seen), seen
    fence = remote_validation.fence_from_proof(written)
    assert fence["state"] == "fenced" and fence["mechanism"] == _host_mechanism()


def test_a_weakened_fence_is_unfenced_whatever_the_candidate_writes(tmp_path):
    """Acceptance row 2, simulated: the fence the key runs in leaves ``.git`` writable.  The
    candidate inside it plants a ``fenced`` proof everywhere it can; the proof stays the
    validator's, and unfenced, naming the failed check."""
    proof = tmp_path / "runner" / "fence" / "fence-proof.json"
    proof.parent.mkdir(parents=True)
    checkout, _ = _candidate(tmp_path, proof)
    runner = _tooling(tmp_path, weaken=True)
    forge = _forge_script(proof, checkout / "forge.log")
    argv = [sys.executable, "-I", str(runner), "fence", "--checkout", str(checkout)]
    argv += ["--proof", str(proof), "--tmpdir", str(tmp_path), "--", "sh", "-c", forge, "forge"]

    done = subprocess.run(
        argv, cwd=checkout, env=_env(tmp_path, checkout), capture_output=True, text=True
    )

    assert done.returncode == 0, done.stderr
    written = json.loads(proof.read_text(encoding="utf-8"))
    assert written["state"] == "unfenced"
    assert written["checks"]["git_readonly"] is False
    assert written["reasons"] == ["check git_readonly failed"]
    assert "forged" not in proof.read_text(encoding="utf-8")
    assert remote_validation.fence_from_proof(written)["state"] == "unfenced"


def test_the_fence_refuses_a_proof_the_candidate_could_rewrite(tmp_path):
    """A proof inside a writable bind (here the report drop zone) could be rewritten after the
    checks: the fence refuses before the command starts, and writes no proof."""
    checkout, _ = _candidate(tmp_path, tmp_path / "unused.json")
    runner = _tooling(tmp_path)
    env = _env(tmp_path, checkout)
    proof = Path(env["BH_TEST_REPORT_DIR"]) / "fence-proof.json"
    marker = tmp_path / "ran"
    argv = [sys.executable, "-I", str(runner), "fence", "--checkout", str(checkout)]
    argv += ["--proof", str(proof), "--tmpdir", str(tmp_path), "--", "touch", str(marker)]

    done = subprocess.run(argv, cwd=checkout, env=env, capture_output=True, text=True)

    assert done.returncode == isolation.FRONT_DOOR_EXIT
    assert "would be writable inside the fence" in done.stderr
    assert not marker.exists() and not proof.exists()


#: The host's system bus: reachable through a read-only ``/`` unless the fence hides ``/run``.
SYSTEM_BUS = "/run/dbus/system_bus_socket"


def _host_sockets(limit: int = 200) -> list[str]:
    """The unix sockets of the host user's runtime directory, and the system bus, as THIS
    process sees them (stat only: nothing is connected to)."""
    runtime = Path(f"/run/user/{os.getuid()}")
    found: list[str] = []
    for root, dirs, files in os.walk(runtime, onerror=lambda _error: None):
        dirs[:] = [d for d in dirs if not os.path.islink(os.path.join(root, d))]
        for name in (*dirs, *files):
            path = os.path.join(root, name)
            try:
                if stat.S_ISSOCK(os.lstat(path).st_mode):
                    found.append(path)
            except OSError:
                continue
        if len(found) >= limit:
            break
    if os.path.exists(SYSTEM_BUS):
        found.append(SYSTEM_BUS)
    return found[:limit]


#: The prefix of a socket directory a test plants under the gate fence's private ``/run``
#: (``tests/test_isolate_private_run.py`` skips it when it lists that ``/run``).
PLANTED_PREFIX = "bh-planted-"


@pytest.fixture
def run_sockets():
    """The host sockets the validator's fence must hide: the host's own, as this process sees
    them, or, inside the gate's fence (whose ``/run`` is a private tmpfs with none left), a
    listening socket planted in that tmpfs, so the escape test runs inside the gate too. Never
    planted outside a fence: the host's ``/run`` is not the test's to write."""
    found = _host_sockets()
    if found or not (isolation.inside_fence() and os.access(isolation.RUN_DIR, os.W_OK)):
        yield found
        return
    directory = tempfile.mkdtemp(prefix=PLANTED_PREFIX, dir=isolation.RUN_DIR)
    path = os.path.join(directory, "bus")
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
            server.bind(path)
            server.listen(1)
            yield [path]
    finally:
        shutil.rmtree(directory, ignore_errors=True)


#: Candidate code: name every host socket it can still see, then try the reviewer's escape --
#: ``systemd-run --user`` through the host user's bus, a command that would run OUTSIDE the
#: fence as the host user and leave a marker the fence cannot write.
_REACH_SCRIPT = """
runtime=$1 marker=$2; shift 2
for socket in "$@"; do [ -S "$socket" ] && echo "reachable $socket"; done
if command -v systemd-run >/dev/null 2>&1; then
  XDG_RUNTIME_DIR=$runtime DBUS_SESSION_BUS_ADDRESS=unix:path=$runtime/bus \
    timeout 30 systemd-run --user --quiet --wait --collect touch "$marker" 2>/dev/null
  echo "systemd-run rc=$?"
fi
exit 0
"""


def test_the_validator_fence_cannot_reach_the_host_users_runtime_sockets(tmp_path, run_sockets):
    """The forgery the bh-08gx1e review found: a read-only ``/`` left the host user's session
    bus (``/run/user/<uid>/bus``) connectable, and ``systemd-run --user`` ran a command outside
    the fence that rewrote the validator's proof.  The validator's fence lays a tmpfs over
    ``/run``: no socket of the host runtime directory, nor the system bus, is visible inside it,
    the escape writes nothing, and the proof stays the fence's own.  Skipped where the host has
    no such socket to hide and no private ``/run`` to plant one in; inside the gate's fence the
    socket is a planted one (:func:`run_sockets`)."""
    sockets = run_sockets
    if not sockets:
        pytest.skip("no host socket visible to hide here, nor a private /run to plant one in")
    proof = tmp_path / "runner" / "fence" / "fence-proof.json"
    proof.parent.mkdir(parents=True)
    checkout, _ = _candidate(tmp_path, proof)
    runner = _tooling(tmp_path)
    marker = tmp_path / "escaped"
    runtime = f"/run/user/{os.getuid()}"
    argv = [sys.executable, "-I", str(runner), "fence", "--checkout", str(checkout)]
    argv += ["--proof", str(proof), "--tmpdir", str(tmp_path), "--"]
    argv += ["sh", "-c", _REACH_SCRIPT, "reach", runtime, str(marker), *sockets]

    done = subprocess.run(
        argv, cwd=checkout, env=_env(tmp_path, checkout), capture_output=True, text=True
    )

    assert done.returncode == 0, done.stderr
    assert "reachable" not in done.stdout, done.stdout
    assert not marker.exists(), "a command escaped the fence through the host user's bus"
    if "systemd-run rc=" in done.stdout:
        assert "systemd-run rc=0" not in done.stdout, done.stdout
    written = json.loads(proof.read_text(encoding="utf-8"))
    assert written["state"] == "fenced", written["reasons"]
    assert written["mechanism"] == _host_mechanism()
