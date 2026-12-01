# ruff: noqa: E501, E701, E702
"""Refusal, upgrade and rollback evidence for PyApp (bh-1avl8r). Needs the online 0.42.5 and 0.42.4 builds."""

import os
import pathlib
import shutil
import subprocess
import time

HERE = pathlib.Path(__file__).resolve().parent
W = HERE / "work"
X = W / "xdg-pa-life"
P5, P4 = W / "bin/bin-pyapp-online-0.42.5", W / "bin/bin-pyapp-online-0.42.4-bh"
ENV = {**os.environ, "XDG_DATA_HOME": str(X / "data"), "XDG_CACHE_HOME": str(X / "cache")}


def run(b, *a):
    t = time.perf_counter()
    p = subprocess.run([str(b), *a], env=ENV, capture_output=True, text=True)
    return (
        p.returncode,
        round((time.perf_counter() - t) * 1000),
        p.stdout.strip(),
        (p.stderr.strip().splitlines() or [""])[-1][:100],
    )


def show(n, r):
    print(f"{n:48s} rc={r[0]:<3} {r[1]:>6} ms out={r[2]!r:10} err={r[3]}")


shutil.rmtree(X, ignore_errors=True)
show("first run 0.42.5 (cold: dist + uv + pkgs)", run(P5, "--version"))
show("warm 0.42.5", run(P5, "--version"))
env5 = next((X / "data/pyapp/beadhive").glob("*/0.42.5"))
py = env5 / "bin/python"
subprocess.run(["uv", "pip", "install", "-q", "--python", str(py), "beadhive==0.42.4"], check=True)
show("payload swapped to 0.42.4 under the 0.42.5 binary", run(P5, "--version"))
subprocess.run(["uv", "pip", "uninstall", "-q", "--python", str(py), "beadhive"], check=True)
show("payload uninstalled under the 0.42.5 binary", run(P5, "--version"))
(env5 / "bin/python").unlink() if False else None
show("upgrade: 0.42.4 binary first run (cache warm)", run(P4, "--version"))
show("upgrade: 0.42.4 binary warm", run(P4, "--version"))
show("rollback: 0.42.5 binary again", run(P5, "--version"))
show("self restore repairs the 0.42.5 env", run(P5, "self", "restore"))
show("  ...then --version", run(P5, "--version"))
print(
    "install dirs:",
    sorted(str(p.relative_to(X / "data")) for p in (X / "data/pyapp/beadhive").glob("*/*")),
)
