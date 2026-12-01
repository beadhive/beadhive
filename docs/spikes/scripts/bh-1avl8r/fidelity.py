# ruff: noqa: E501, E701, E702
"""G2 fidelity harness (bh-1avl8r): exit codes, stdin, signals, TTY, hooks, bh-mcp stdio.

Usage: fidelity.py <name>=<bindir>[,KEY=VAL...] ...   (the first candidate is the reference)
Each bindir holds `bh` and `bh-mcp` (the payload scripts themselves, or symlinks to a shim).
Output: one JSON object per candidate, plus a diff of every observation against the reference.
"""

import json
import os
import pty
import re
import select
import signal
import subprocess
import sys
import time

HOOKS = "/data/bees/agents/claude/plugins/cache/beadhive/bh/0.9.0/scripts"
REPO = os.environ.get("BH_REPO", os.getcwd())
ANSI_TIME = re.compile(rb"\d+(\.\d+)?s")


def env_for(bindir, extra):
    e = dict(os.environ)
    e["PATH"] = bindir + ":" + e["PATH"]
    e.update(extra)
    return e


def run(cmd, env, cwd=REPO, stdin=b"", timeout=60):
    p = subprocess.run(cmd, env=env, cwd=cwd, input=stdin, capture_output=True, timeout=timeout)
    return {
        "rc": p.returncode,
        "out": p.stdout.decode("utf-8", "replace"),
        "err": p.stderr.decode("utf-8", "replace"),
    }


def mcp_session(env, close_how="eof"):
    """Speak MCP JSON-RPC over stdio; return the responses and how the server ended."""
    # a backgrounded parent hands its children SIGINT=SIG_IGN; reset it so INT means INT
    p = subprocess.Popen(
        ["bh-mcp"],
        env=env,
        cwd=REPO,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
        preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL),
    )

    def send(o):
        p.stdin.write((json.dumps(o) + "\n").encode())
        p.stdin.flush()

    def recv():
        line = p.stdout.readline()
        return json.loads(line) if line else None

    send(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "fid", "version": "0"},
            },
        }
    )
    r1 = recv()
    send({"jsonrpc": "2.0", "method": "notifications/initialized"})
    send({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    r2 = recv()
    res = {
        "init": (r1 or {}).get("result", {}).get("serverInfo", {}).get("name"),
        "ntools": len((r2 or {}).get("result", {}).get("tools", [])),
    }
    t0 = time.perf_counter()
    if close_how == "eof":
        p.stdin.close()
    elif close_how == "int_group":  # killpg: every process in the group gets it, si_code=SI_USER
        os.killpg(p.pid, signal.SIGINT)
    else:
        sig = {"int": signal.SIGINT, "term": signal.SIGTERM}[close_how]
        os.kill(p.pid, sig)
    try:
        p.wait(timeout=20)
    except subprocess.TimeoutExpired:
        p.kill()
        p.wait()
        res["hung"] = True
    res["rc"] = p.returncode
    res["exit_ms"] = round((time.perf_counter() - t0) * 1000)
    return res


def tty_run(cmd, env):
    pid, fd = pty.fork()
    if pid == 0:
        os.chdir(REPO)
        os.execvpe(cmd[0], cmd, env)
    buf = b""
    while True:
        r, _, _ = select.select([fd], [], [], 30)
        if not r:
            break
        try:
            d = os.read(fd, 65536)
        except OSError:
            break
        if not d:
            break
        buf += d
    _, st = os.waitpid(pid, 0)
    return {
        "rc": os.waitstatus_to_exitcode(st),
        "bytes": len(buf),
        "ansi": buf.count(b"\x1b["),
        "lines": buf.count(b"\n"),
    }


def tty_ctrlc(env):
    """bh-mcp on a pty; type Ctrl-C (a kernel-generated SIGINT to the foreground group)."""
    pid, fd = pty.fork()
    if pid == 0:
        signal.signal(signal.SIGINT, signal.SIG_DFL)
        os.chdir(REPO)
        os.execvpe("bh-mcp", ["bh-mcp"], env)
    time.sleep(8)  # let the server finish importing and start reading
    os.write(fd, b"\x03")
    t0 = time.perf_counter()
    rc = None
    while time.perf_counter() - t0 < 20:
        if select.select([fd], [], [], 0.05)[0]:
            try:
                os.read(fd, 65536)
            except OSError:
                pass
        r, st = os.waitpid(pid, os.WNOHANG)
        if r:
            rc = os.waitstatus_to_exitcode(st)
            break
    if rc is None:
        os.kill(pid, signal.SIGKILL)
        os.waitpid(pid, 0)
    return {"rc": rc, "hung": rc is None, "exit_ms": round((time.perf_counter() - t0) * 1000)}


def sig_during_run(env, how, sig):
    """Signal a running `bh hive context` (about 3 s of imports) after 1.2 s; report how it ended.
    how = pid (kill the launched pid) | group (killpg, SI_USER) | pty (type Ctrl-C, SI_KERNEL)."""
    cmd = ["bh", "hive", "context", "--hook-json"]
    if how == "pty":
        pid, fd = pty.fork()
        if pid == 0:
            signal.signal(signal.SIGINT, signal.SIG_DFL)
            os.chdir(REPO)
            os.execvpe(cmd[0], cmd, {**env, "BH_SKIP_SETUP_CHECK": "1"})
        time.sleep(1.2)
        os.write(fd, b"\x03")
        t0 = time.perf_counter()
        rc = None
        while time.perf_counter() - t0 < 20:
            if select.select([fd], [], [], 0.05)[0]:
                try:
                    os.read(fd, 65536)
                except OSError:
                    pass
            r, st = os.waitpid(pid, os.WNOHANG)
            if r:
                rc = os.waitstatus_to_exitcode(st)
                break
        if rc is None:
            os.kill(pid, signal.SIGKILL)
            os.waitpid(pid, 0)
        return {"rc": rc}
    p = subprocess.Popen(
        cmd,
        env={**env, "BH_SKIP_SETUP_CHECK": "1"},
        cwd=REPO,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
        preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL),
    )
    time.sleep(1.2)
    (os.killpg if how == "group" else os.kill)(p.pid, sig)
    try:
        p.wait(timeout=20)
    except subprocess.TimeoutExpired:
        p.kill()
        p.wait()
        return {"rc": "hung"}
    return {"rc": p.returncode}


def observe(name, bindir, extra):
    env = env_for(bindir, extra)
    only = os.environ.get("FID_ONLY")
    T = {}
    T["version"] = lambda: run(["bh", "--version"], env)
    T["badcmd"] = lambda: run(["bh", "nosuchcmd"], env)
    T["badflag"] = lambda: run(["bh", "--nosuchflag"], env)
    T["help_pipe"] = lambda: run(["bh", "--help"], env)
    T["hive_notahive"] = lambda: run(["bh", "hive", "context", "--hook-json"], env, cwd="/tmp")
    T["hook_preflight"] = lambda: run([HOOKS + "/bh-preflight.sh"], env)
    T["hook_hive_context"] = lambda: run([HOOKS + "/hive-context.sh"], env)
    T["hook_hive_context_nonhive"] = lambda: run([HOOKS + "/hive-context.sh"], env, cwd="/tmp")
    T["stdin_empty"] = lambda: run(["bh", "--version"], env, stdin=b"")
    T["mcp_eof"] = lambda: mcp_session(env, "eof")
    T["mcp_int"] = lambda: mcp_session(env, "int")
    T["mcp_term"] = lambda: mcp_session(env, "term")
    T["mcp_int_group"] = lambda: mcp_session(env, "int_group")
    T["sig_int_pid"] = lambda: sig_during_run(env, "pid", signal.SIGINT)
    T["sig_int_group"] = lambda: sig_during_run(env, "group", signal.SIGINT)
    T["sig_int_pty"] = lambda: sig_during_run(env, "pty", signal.SIGINT)
    T["sig_term_pid"] = lambda: sig_during_run(env, "pid", signal.SIGTERM)
    T["sig_term_group"] = lambda: sig_during_run(env, "group", signal.SIGTERM)
    T["tty_ctrlc"] = lambda: tty_ctrlc(env)
    T["tty_help"] = lambda: tty_run(["bh", "--help"], env)
    T["tty_version"] = lambda: tty_run(["bh", "--version"], env)
    return {k: f() for k, f in T.items() if not only or k.startswith(tuple(only.split(",")))}


def main():
    cands = []
    for a in sys.argv[1:]:
        name, rest = a.split("=", 1)
        parts = rest.split(",")
        cands.append((name, parts[0], dict(p.split("=", 1) for p in parts[1:])))
    results = {n: observe(n, b, e) for n, b, e in cands}
    ref = cands[0][0]
    print(json.dumps(results, indent=1))
    print("\n== differences vs", ref)
    for n, _, _ in cands[1:]:
        for k, v in results[n].items():
            r = results[ref][k]
            if isinstance(v, dict) and "exit_ms" in v:
                same = {x: v[x] for x in v if x != "exit_ms"} == {
                    x: r[x] for x in r if x != "exit_ms"
                }
            else:
                same = v == r
            print(
                f"{n:22s} {k:28s} {'same' if same else 'DIFF'}",
                "" if same else json.dumps(v)[:300] + " vs " + json.dumps(r)[:300],
            )


main()
