"""Fixture hive for spike bh-y2pzwq: build it, reset it, dump it, and run bh against it.

Every subcommand must run INSIDE the hermetic fence (`scripts/hermetic.sh`); each one refuses
to start unless `BH_HERMETIC_FENCE=1`. The fixture copies the shape `tests/harness/hive.py`
builds for the integration suite (a main clone under `$GIT_WORKSPACE`, a `bd` store on a PRIVATE
shared Dolt server, a managed-repo entry in `$BH_CONFIG`, a minted `host.yaml` under `$BH_HOME`),
with fixed names so recordings are stable. bd 1.3.4 initialises in shared-server mode, as
`tests/stateful_fixtures.py::_sandbox_shared_server` documents, so the store is served by a
`dolt sql-server` that `bd` auto-starts from `$BEADS_SHARED_SERVER_DIR` on loopback. Inside the
fence that loopback is the fence's own network namespace and the server dies with the fence's PID
namespace: it is never the factory's server. The fixture is built AT the live path and then
snapshotted, because the server's config holds absolute paths:

    build   build work/fixture-live, stop its server, snapshot it to work/fixture-pristine
            (once; bead ids are recorded in ids.json)
    reset   stop the live server, replace work/fixture-live with the snapshot  (--db-reset)
    dump    print the fixture's bead, config and git state, volatile fields dropped (--db-dump)
    bh ...  run bh against work/fixture-live with an isolated environment (the recorded command)

The `bh` subcommand picks the bh environment from `BHY2_BH` (a directory with `bin/bh`) or,
when unset, from the one-line file `work/original.txt`. Flipping that file is how the drift run
swaps the "original" between bh versions without touching the recorded cases.
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
WORK = os.path.join(HERE, "work")
PRISTINE = os.path.join(WORK, "fixture-pristine")
LIVE = os.path.join(WORK, "fixture-live")
ORG, REPO, PREFIX = "fixorg", "fixhive", "fx"
HOST_ID = "00000000-0000-4000-8000-00000000f1c5"
HOME = os.environ.get("HOME", "/nonexistent")
# nix-profile first: ~/.local/bin/dolt is a symlink into ~/.local/share, which the fence hides.
TOOL_PATH = ":".join(
    [f"{HOME}/.nix-profile/bin", f"{HOME}/.local/bin", "/usr/local/bin", "/usr/bin", "/bin"]
)


def _in_fence() -> bool:
    """True inside bubblewrap. The env marker alone is not enough: rust-anything clears the
    environment of every recorded case, so the PID-namespace init (bwrap is pid 1) is checked."""
    try:
        with open("/proc/1/comm") as f:
            pid1 = f.read().strip()
    except OSError:
        pid1 = ""
    return pid1 == "bwrap"


def _require_fence() -> None:
    if not _in_fence():
        sys.exit("fixture.py: refusing to run outside scripts/hermetic.sh (pid 1 is not bwrap)")


def env_for(root: str) -> dict[str, str]:
    """The whole environment bh and bd see: nothing inherited but HOME's tool paths."""
    return {
        "PATH": TOOL_PATH,
        "BD_DISABLE_METRICS": "1",
        "BEADS_DOLT_SHARED_SERVER": "1",
        "BEADS_SHARED_SERVER_DIR": os.path.join(root, "shared-server"),
        "BEADS_DOLT_SERVER_PORT": "3308",
        "HOME": os.path.join(root, "userhome"),
        "LANG": "C.UTF-8",
        "GIT_WORKSPACE": os.path.join(root, "workspace"),
        "BH_WORKTREES": os.path.join(root, "wts"),
        "BH_HOME": os.path.join(root, "bhhome"),
        "BH_CONFIG": os.path.join(root, "config.yaml"),
        "GIT_CONFIG_GLOBAL": os.path.join(root, "gitconfig"),
        "GIT_CONFIG_SYSTEM": os.devnull,
        "PAGER": "cat",
        "GIT_PAGER": "cat",
        "GIT_TERMINAL_PROMPT": "0",
        "BD_NON_INTERACTIVE": "1",
        "NO_COLOR": "1",
        # The suite's own bypass (tests/stateful_fixtures.py): the setup gate probes the host.
        "BH_SKIP_SETUP_CHECK": "1",
        "TZ": "UTC",
    }


def main_clone(root: str) -> str:
    return os.path.join(root, "workspace", "github", ORG, REPO)


def _run(cmd: list[str], root: str, cwd: str) -> str:
    res = subprocess.run(cmd, cwd=cwd, env=env_for(root), capture_output=True, text=True)
    if res.returncode != 0:
        sys.exit(f"{' '.join(cmd)} -> {res.returncode}\n{res.stdout}{res.stderr}")
    return res.stdout


def _stop_server(root: str) -> None:
    """Stop the fixture's dolt sql-server, if one from THIS fence is running. A pid file left by
    an earlier fence names a pid in a dead namespace, so the pid is checked to be dolt first."""
    pidfile = os.path.join(root, "shared-server", "dolt-server.pid")
    try:
        with open(pidfile) as f:
            pid = int(f.read().strip())
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            cmdline = f.read()
    except (OSError, ValueError):
        return
    if b"dolt" not in cmdline or b"sql-server" not in cmdline:
        return
    os.kill(pid, signal.SIGTERM)
    for _ in range(200):
        if not os.path.exists(f"/proc/{pid}"):
            return
        try:
            with open(f"/proc/{pid}/stat") as f:
                if f.read().split()[2] == "Z":
                    return
        except OSError:
            return
        time.sleep(0.05)
    os.kill(pid, signal.SIGKILL)


def build() -> None:
    _require_fence()
    _stop_server(LIVE)
    for old in (PRISTINE, LIVE):
        if os.path.exists(old):
            shutil.rmtree(old)
    root = LIVE
    for sub in ("workspace", "wts", "bhhome", "userhome"):
        os.makedirs(os.path.join(root, sub))
    with open(os.path.join(root, "gitconfig"), "w") as f:
        f.write("[core]\n\texcludesFile = /dev/null\n[init]\n\tdefaultBranch = main\n")
    with open(os.path.join(root, "bhhome", "host.yaml"), "w") as f:
        f.write(f"host_id: {HOST_ID}\nlabel: fixture-host\nsigning_key: ''\n")
    main = main_clone(root)
    os.makedirs(main)
    git = ["git", "-c", "user.name=Fixture Human", "-c", "user.email=human@fixture"]
    _run(["git", "init", "-q", "-b", "main"], root, main)
    with open(os.path.join(main, ".git", "config"), "a") as f:
        f.write("[user]\n\tname = Fixture Human\n\temail = human@fixture\n")
    with open(os.path.join(main, "README.md"), "w") as f:
        f.write("# fixture hive\n")
    with open(os.path.join(main, ".gitignore"), "w") as f:
        f.write(".beads/\nAGENTS.md\nCLAUDE.md\n.codex/\n")
    _run([*git, "add", "-A"], root, main)
    when = "2026-01-01T00:00:00Z"
    stamp = {"GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when}
    res = subprocess.run(
        [*git, "commit", "-qm", "chore: init"],
        cwd=main,
        env={**env_for(root), **stamp},
        capture_output=True,
        text=True,
    )
    if res.returncode != 0:
        sys.exit(res.stderr)
    _run(["git", "config", "beads.role", "maintainer"], root, main)
    # `bh hub.ensure_store`'s mint: `bd init --shared-server` and the durable config key.
    _run(["bd", "init", "--shared-server", "--prefix", PREFIX, "--quiet"], root, main)
    _run(["bd", "config", "set", "dolt.shared-server", "true"], root, main)
    with open(os.path.join(root, "config.yaml"), "w") as f:
        f.write(
            "schema_version: 1\n"
            "providers: [github]\n"
            "managed_repos:\n"
            f"- provider: github\n  org: {ORG}\n  repo: {REPO}\n  prefix: {PREFIX}\n"
            "  kind: personal\n"
            "  work:\n"
            "    validate_cmd: 'true'\n"
            "    review_gate: human\n"
            "    integration_branch: main\n"
            "    beads:\n      route: api+cli-fallback\n"
        )

    def create(title: str, *extra: str) -> str:
        out = _run(["bd", "create", title, "--json", *extra], root, main)
        return json.loads(out)["id"]

    ids = {
        "epic": create("Fixture epic", "--type", "epic", "--priority", "1"),
        "task_a": create("Fixture task A", "--type", "task", "--priority", "2"),
        "task_b": create("Fixture task B", "--type", "task", "--priority", "2"),
        "bug": create("Fixture bug", "--type", "bug", "--priority", "0"),
    }
    _run(["bd", "dep", "add", ids["task_b"], ids["task_a"]], root, main)
    _run(["bd", "label", "add", ids["task_a"], "area:fixture"], root, main)
    with open(os.path.join(root, "ids.json"), "w") as f:
        json.dump(ids, f, indent=2, sort_keys=True)
        f.write("\n")
    _stop_server(LIVE)
    shutil.copytree(LIVE, PRISTINE, symlinks=True)
    print(json.dumps(ids, indent=2, sort_keys=True))


def reset() -> None:
    _require_fence()
    _stop_server(LIVE)
    if os.path.exists(LIVE):
        shutil.rmtree(LIVE)
    shutil.copytree(PRISTINE, LIVE, symlinks=True)
    # bh's own bd calls do not auto-start the server, so the fixture starts it. Detached from
    # every pipe: rust-anything waits for the case's pipes, and a server holding one would hang it.
    subprocess.run(
        ["bd", "dolt", "start"],
        cwd=main_clone(LIVE),
        env=env_for(LIVE),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        check=True,
    )


_VOLATILE = {
    "created_at",
    "updated_at",
    "closed_at",
    "started_at",
    "lease_expires_at",
    "heartbeat_at",
    "content_hash",
    "revision",
    "_meta",
}


def _stable(value):
    if isinstance(value, dict):
        return {k: _stable(v) for k, v in sorted(value.items()) if k not in _VOLATILE}
    if isinstance(value, list):
        return [_stable(v) for v in value]
    return value


def dump() -> None:
    _require_fence()
    main = main_clone(LIVE)
    beads = json.loads(_run(["bd", "list", "--all", "--json", "--limit", "0"], LIVE, main))
    beads = sorted((_stable(b) for b in beads), key=lambda b: b.get("id", ""))
    print("== beads")
    print(json.dumps(beads, indent=1, sort_keys=True))
    print("== config.yaml")
    with open(os.path.join(LIVE, "config.yaml")) as f:
        print(f.read(), end="")
    print("== git branches")
    print(_run(["git", "branch", "--list", "--format=%(refname:short)"], LIVE, main), end="")
    print("== git worktrees")
    print(_run(["git", "worktree", "list", "--porcelain"], LIVE, main).count("worktree "))


def bh(args: list[str]) -> None:
    _require_fence()
    target = os.environ.get("BHY2_BH")
    if not target:
        with open(os.path.join(WORK, "original.txt")) as f:
            target = os.path.join(WORK, f.read().strip())
    exe = os.path.join(target, "bin", "bh")
    os.chdir(main_clone(LIVE))
    os.execve(exe, ["bh", *args], env_for(LIVE))


if __name__ == "__main__":
    verb, rest = (sys.argv[1], sys.argv[2:]) if len(sys.argv) > 1 else ("", [])
    if verb == "build":
        build()
    elif verb == "reset":
        reset()
    elif verb == "dump":
        dump()
    elif verb == "bh":
        bh(rest)
    else:
        sys.exit("usage: fixture.py build|reset|dump|bh <args>")
