# Runs a command on a pseudo-terminal, as an interactive shell would, and drives it from a
# step list: ["expect", text] reads until text appears; ["send", text] types it (so "\x03" is
# Ctrl-C). Prints one JSON line: the transcript, the exit code and the terminating signal.
#
# usage: pty_driver.py '<json: {"cmd": [...], "env": {...}, "steps": [...]}>'
# Steps are synchronised on output, never on time; the only clock is a hang guard.
import json
import os
import pty
import select
import signal
import sys

spec = json.loads(sys.argv[1])
HANG_GUARD = 120.0

pid, master = pty.fork()
if pid == 0:
    os.execvpe(spec["cmd"][0], spec["cmd"], spec["env"])

transcript = b""
pending = b""


def read_more():
    global transcript, pending
    ready, _, _ = select.select([master], [], [], HANG_GUARD)
    if not ready:
        os.kill(pid, signal.SIGKILL)
        raise SystemExit("pty_driver: hang guard expired")
    try:
        chunk = os.read(master, 4096)
    except OSError:
        chunk = b""
    transcript += chunk
    pending += chunk
    return bool(chunk)


for kind, text in spec["steps"]:
    if kind == "send":
        os.write(master, text.encode())
    else:
        want = text.encode()
        while want not in pending:
            if not read_more():
                os.kill(pid, signal.SIGKILL)
                raise SystemExit(f"pty_driver: eof before {text!r}")
        pending = pending.split(want, 1)[1]

while read_more():
    pass
_, status = os.waitpid(pid, 0)
print(
    json.dumps(
        {
            "out": transcript.decode("utf-8", "replace").replace("\r\n", "\n"),
            "code": os.WEXITSTATUS(status) if os.WIFEXITED(status) else None,
            "signal": os.WTERMSIG(status) if os.WIFSIGNALED(status) else None,
        }
    )
)
