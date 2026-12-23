# The fidelity suite's payload: one script installed under every entry-point name, steered by
# the PROBE environment variable. It stands in for the Python payload so the suite is
# deterministic and needs no real beadhive. Readiness is announced on stdout ("ready"), so a
# test sends a signal only after the handlers it exercises are installed.
import hashlib
import json
import os
import select
import signal
import socket
import sys

SIGS = {"INT": signal.SIGINT, "TERM": signal.SIGTERM, "HUP": signal.SIGHUP, "QUIT": signal.SIGQUIT}


def say(text):
    sys.stdout.write(text + "\n")
    sys.stdout.flush()


scenario = os.environ.get("PROBE", "argv")

if scenario == "exit":
    sys.exit(int(os.environ.get("PROBE_CODE", "0")))

elif scenario == "argv":
    say(
        json.dumps(
            {
                "name": os.path.basename(sys.argv[0]),
                "args": sys.argv[1:],
                "tty": [sys.stdin.isatty(), sys.stdout.isatty(), sys.stderr.isatty()],
                "guard": os.environ.get("BH_SHIM_EXEC_PID", ""),
            }
        )
    )
    sys.stderr.write("on stderr\n")

elif scenario == "stdin":
    data = sys.stdin.buffer.read()
    say(f"len={len(data)} sha={hashlib.sha256(data).hexdigest()}")

elif scenario == "wait":
    # Handlers installed, then "ready"; each signal is announced and counted; the run ends
    # when the test sends a line, with the count of signals that arrived by then.
    seen = []

    def handler(num, _frame):
        name = signal.Signals(num).name[3:]
        seen.append(name)
        # os.write, not print: a second signal can land while this handler is running.
        os.write(1, ("got " + name + "\n").encode())

    for num in SIGS.values():
        signal.signal(num, handler)
    # A signal that lands after "ready" but before this process blocks must not be lost:
    # the C-level handler writes it to the wakeup socket, which select sees whenever it
    # looks. (A bare blocking readline would not run the Python handler until it returned.)
    wake_r, wake_w = socket.socketpair()
    wake_w.setblocking(False)
    signal.set_wakeup_fd(wake_w.fileno())
    say("ready")
    if os.environ.get("PROBE_KILL_PARENT"):
        # A kill(2) from inside the session, aimed at the shim that spawned this process.
        os.kill(os.getppid(), signal.SIGINT)
    while True:
        ready, _, _ = select.select([sys.stdin, wake_r], [], [])
        if wake_r in ready:
            wake_r.recv(64)
        if sys.stdin in ready:
            sys.stdin.readline()
            break
    say(f"final n={len(seen)}")
    sys.exit(int(os.environ.get("PROBE_CODE", "42")))

elif scenario == "die":
    # Default dispositions, so the first signal kills this process.
    for num in SIGS.values():
        signal.signal(num, signal.SIG_DFL)
    say("ready")
    sys.stdin.read()
    say("stdin closed")

elif scenario == "mcp":
    # A stdio JSON-RPC loop: one request per line, one response per line, exit 0 at EOF.
    for line in sys.stdin:
        req = json.loads(line)
        if "id" in req:
            result = {"initialize": {"serverInfo": {"name": "probe"}}}.get(req["method"], {})
            say(json.dumps({"jsonrpc": "2.0", "id": req["id"], "result": result}))
        else:
            sys.stderr.write(f"notification {req['method']}\n")
            sys.stderr.flush()

elif scenario == "mcp-idle":
    signal.signal(signal.SIGTERM, signal.SIG_DFL)
    say("ready")
    sys.stdin.read()

elif scenario == "hook-bh":
    # `bh` as the SessionStart hooks use it.
    args = sys.argv[1:]
    if args == ["--version"]:
        say(os.environ.get("PROBE_VERSION", "bh 0.43.0"))
    elif args == ["hive", "context", "--hook-json"]:
        if os.environ.get("PROBE_HIVE") == "1":
            say(
                json.dumps(
                    ensure_ascii=False,
                    obj={
                        "hookSpecificOutput": {
                            "hookEventName": "SessionStart",
                            "additionalContext": "AGF steering for a registered hive: café ✓",
                        }
                    },
                )
            )
    else:
        sys.exit(2)

else:
    sys.exit(99)
