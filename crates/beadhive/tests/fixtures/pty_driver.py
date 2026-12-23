# Runs a command on a pseudo-terminal, as an interactive shell would, and drives it from a
# step list: ["expect", text] reads until text appears; ["send", text] types it (so "\x03" is
# Ctrl-C); ["kill", "TERM"] signals the command's pid alone. Prints one JSON line: the
# transcript, the exit code and the terminating signal.
#
# End of stream before an expected text is a failure that says which end it was: the payload
# exited (with its code or signal), or it closed the pty and was still running. Either way
# the transcript so far is printed, since what came instead of the text is the evidence.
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


def end_of_stream():
    # Killing settles, without a clock, whether the payload had ended by itself: a process that
    # is already exiting keeps its own status, one still running reports this SIGKILL.
    os.kill(pid, signal.SIGKILL)
    _, status = os.waitpid(pid, 0)
    if os.WIFEXITED(status):
        return f"payload exited with code {os.WEXITSTATUS(status)}"
    if os.WTERMSIG(status) != signal.SIGKILL:
        return f"payload was killed by signal {os.WTERMSIG(status)}"
    return "pty closed early, payload still running,"


for kind, text in spec["steps"]:
    if kind == "send":
        os.write(master, text.encode())
    elif kind == "kill":
        os.kill(pid, signal.Signals["SIG" + text])
    else:
        want = text.encode()
        while want not in pending:
            if not read_more():
                raise SystemExit(
                    f"pty_driver: {end_of_stream()} before {text!r}; transcript: {transcript!r}"
                )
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
