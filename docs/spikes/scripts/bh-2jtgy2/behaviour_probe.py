"""bh-2jtgy2: the same bd commands on bd 1.3.4 and the 1.4.0 test binary, each on a FRESH store.

Run ONLY inside the isolation fence (it refuses otherwise), from the checkout root::

    TMPDIR=<a disk dir> ./scripts/isolate --profile gate -- uv run --no-sync python \
        docs/spikes/scripts/bh-2jtgy2/behaviour_probe.py <bd-1.3.4> <bd-1.4.0>

Every store is a new ``git init`` + ``bd init --server`` directory under the fence's private
``TMPDIR``, with the shared-server variables removed and its own ``DOLT_ROOT_PATH``; every server
it starts is stopped by the pid its pidfile records. Prints one block per (case, version): the
command, its exit code and the first lines of its output. Tokens and credentials: none are used.
"""

from __future__ import annotations

import contextlib
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

SHARED = ("BEADS_DOLT_SHARED_SERVER", "BEADS_SHARED_SERVER_DIR", "BEADS_DOLT_SERVER_PORT")


def refuse_unfenced() -> None:
    if os.environ.get("BH_HERMETIC_FENCE") != "1":
        sys.exit("behaviour_probe: run only inside scripts/isolate (BH_HERMETIC_FENCE=1)")
    with socket.socket() as probe:
        probe.settimeout(2)
        if probe.connect_ex(("127.0.0.1", 3308)) == 0:
            sys.exit("behaviour_probe: 127.0.0.1:3308 answers; refusing")


def base_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in SHARED and not k.startswith("BD_ALLOW")}
    root = tempfile.mkdtemp(prefix="doltroot-")
    for key, value in (("user.name", "probe"), ("user.email", "probe@example.invalid")):
        subprocess.run(
            ["dolt", "config", "--global", "--add", key, value],
            env={**env, "DOLT_ROOT_PATH": root},
            capture_output=True,
            check=True,
        )
    env["DOLT_ROOT_PATH"] = root
    return env


def run(bd: str, store: Path, env: dict[str, str], *args: str) -> tuple[int, str]:
    done = subprocess.run(
        [bd, *args], cwd=store, env=env, capture_output=True, text=True, timeout=120
    )
    return done.returncode, (done.stdout + done.stderr).strip()


def new_store(bd: str, env: dict[str, str]) -> Path:
    store = Path(tempfile.mkdtemp(prefix="probe-store-"))
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=store, check=True)
    rc, out = run(bd, store, env, "init", "--server", "--prefix", "pb", "--non-interactive")
    if rc != 0:
        raise RuntimeError(f"bd init failed: {out[-400:]}")
    return store


def reap(store: Path) -> None:
    beads = store / ".beads"
    for pid_file, is_json in (
        (beads / "dolt-server.pid", False),
        (beads / "dolt" / "proxy.pid", True),
    ):
        with contextlib.suppress(OSError, ValueError, KeyError, json.JSONDecodeError):
            text = pid_file.read_text().strip()
            pid = int(json.loads(text)["pid"]) if is_json else int(text)
            os.kill(pid, signal.SIGTERM)
    time.sleep(0.5)


def http_context(bd: str, store: Path, env: dict[str, str]) -> dict:
    """``GET /v0/beads/context`` from a plain loopback ``bd serve`` on the store, then stop it."""
    import urllib.request

    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]
    serve = subprocess.Popen(
        [bd, "serve", "--addr", f"127.0.0.1:{port}"],
        cwd=store,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        for _ in range(300):
            with contextlib.suppress(OSError):
                url = f"http://127.0.0.1:{port}/v0/beads/context"
                with urllib.request.urlopen(url, timeout=5) as response:  # noqa: S310 - loopback
                    return json.loads(response.read())
            time.sleep(0.1)
        return {}
    finally:
        serve.terminate()
        serve.wait(timeout=30)


def create(bd: str, store: Path, env: dict[str, str], title: str) -> str:
    rc, out = run(bd, store, env, "create", "--title", title, "--type", "task", "--json")
    assert rc == 0, out
    return json.loads(out[out.index("{") :])["id"]


def show(label: str, rc: int, out: str, lines: int = 4) -> None:
    head = "\n    ".join(out.splitlines()[:lines])
    print(f"  {label}: rc={rc}\n    {head}")


def probe(version: str, bd: str) -> None:
    env = base_env()
    store = new_store(bd, env)
    try:
        print(f"=== bd {version} ({bd})")
        context = http_context(bd, store, env)
        caps = sorted(context.get("capabilities") or [])
        print(f"  GET /v0/beads/context keys: {sorted(context)}")
        for key in ("api_version", "wire_revision", "min_client_wire_revision", "bd_version"):
            print(f"    {key} = {context.get(key)!r}")
        print(f"  capabilities ({len(caps)}): {' '.join(caps)}")
        a = create(bd, store, env, "probe a")
        b = create(bd, store, env, "probe b")
        show("update --claim", *run(bd, store, env, "update", a, "--claim", "--actor", "dev/p"))
        show(
            "heartbeat (holder)", *run(bd, store, env, "heartbeat", a, "--actor", "dev/p", "--json")
        )
        show("heartbeat (not holder)", *run(bd, store, env, "heartbeat", b, "--actor", "dev/p"))
        show("update --metadata null", *run(bd, store, env, "update", a, "--metadata", "null"))
        show("update --metadata '[1]'", *run(bd, store, env, "update", a, "--metadata", "[1]"))
        show(
            "update --metadata {k:v}", *run(bd, store, env, "update", a, "--metadata", '{"k":"v"}')
        )
        show("dep add external", *run(bd, store, env, "dep", "add", b, "external:other:cap"))
        show("update --claim (external dep)", *run(bd, store, env, "update", b, "--claim"))
        show("close (external dep)", *run(bd, store, env, "close", b, "--reason", "probe"))
        rc, out = run(bd, store, env, "gate", "create", "--blocks", a, "--type", "human", "--json")
        show("gate create human", rc, out, 2)
        show("gate check", *run(bd, store, env, "gate", "check"))
        show("gate check --limit -1", *run(bd, store, env, "gate", "check", "--limit", "-1"))
        show("close (claimed, gated)", *run(bd, store, env, "close", a, "--reason", "probe"))
    finally:
        reap(store)


def main() -> None:
    refuse_unfenced()
    old, new = sys.argv[1], sys.argv[2]
    for version, bd in (("1.3.4", old), ("1.4.0", new)):
        try:
            probe(version, bd)
        except Exception as exc:  # noqa: BLE001 - a probe reports, never stops the other version
            print(f"  probe aborted: {exc}")


if __name__ == "__main__":
    main()
