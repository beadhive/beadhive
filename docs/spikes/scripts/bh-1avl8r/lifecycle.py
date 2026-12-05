# ruff: noqa: E501, E701, E702
"""Refusal, upgrade and rollback evidence for the custom shim (bh-1avl8r).
Needs work/bin/bhshim-0.42.5-online, and work/bin/bhshim-0.42.4-online (built with
BHSHIM_PKG_VERSION=0.42.4). Prints one line per scenario: name, exit code, first stderr line."""

import os
import pathlib
import shutil
import subprocess
import time

HERE = pathlib.Path(__file__).resolve().parent
W = HERE / "work"
ROOT = W / "home-life" / "payload"
S5, S4 = W / "bin/bhshim-0.42.5-online", W / "bin/bhshim-0.42.4-online"
ENV = {**os.environ, "BHSHIM_PAYLOAD_ROOT": str(ROOT)}


def run(shim, *a):
    t = time.perf_counter()
    p = subprocess.run([str(shim), *a], env=ENV, capture_output=True, text=True)
    ms = round((time.perf_counter() - t) * 1000)
    line = (p.stderr.strip().splitlines() or [""])[0][:110]
    return p.returncode, ms, p.stdout.strip(), line


def show(name, r):
    print(f"{name:44s} rc={r[0]:<3} {r[1]:>6} ms  out={r[2]!r:10} err={r[3]}")


def stamp(v="0.42.5"):
    return ROOT / v / ".bh-stamp"


def reset():
    shutil.rmtree(W / "home-life", ignore_errors=True)
    run(S5, "--version")


shutil.rmtree(W / "home-life", ignore_errors=True)
show("first install + --version (uv cache warm)", run(S5, "--version"))
show("warm", run(S5, "--version"))
good = stamp().read_text()
for name, new in [
    ("stamp package=0.42.4 (refusal 1)", good.replace("package=0.42.5", "package=0.42.4")),
    ("stamp wire=2.37.0 (refusal 2)", good.replace("wire=2.38.0", "wire=2.37.0")),
    ("stamp wire=1.4.0 deprecated (refusal 3)", good.replace("wire=2.38.0", "wire=1.4.0")),
]:
    stamp().write_text(new)
    show(name, run(S5, "--version"))
stamp().write_text(good.replace("hash=", "hash=00"))
show("stamp hash tampered (warm path)", run(S5, "--version"))
stamp().write_text("garbage")
show("stamp unreadable, payload intact (recovers)", run(S5, "--version"))
show("  ...after recovery", run(S5, "--version"))
stamp().unlink()
subprocess.run(
    ["uv", "pip", "uninstall", "-q", "--python", str(ROOT / "0.42.5/bin/python"), "beadhive"],
    check=True,
)
show("no stamp + payload gone (refusal 4)", run(S5, "--version"))
reset()
stamp().unlink()
subprocess.run(
    ["uv", "pip", "install", "-q", "--python", str(ROOT / "0.42.5/bin/python"), "beadhive==0.42.4"],
    check=True,
)
show("no stamp + payload is 0.42.4 (refusal 1)", run(S5, "--version"))
reset()
(ROOT / "0.42.5/.installing").write_text("")
stamp().unlink()
show("interrupted install marker -> reinstall", run(S5, "--version"))
show("  ...then warm", run(S5, "--version"))
# upgrade / rollback: payload dirs are keyed by package version, so they sit side by side
if S4.exists():
    show("upgrade: 0.42.4 shim first run", run(S4, "--version"))
    show("upgrade: 0.42.4 shim warm", run(S4, "--version"))
    show("rollback: 0.42.5 shim again (no reinstall)", run(S5, "--version"))
    print("payload dirs:", sorted(p.name for p in ROOT.iterdir()))
