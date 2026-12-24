"""Real `bd` (embedded Dolt) seam for the harness — no fake to maintain.

Thin wrappers around the bd binary, always scoped to a repo via `-C`. `bd` is the real
process so deps/ready/gate/merge-slot/dolt-push-pull are exercised for real.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from beadhive.run import run
from harness.bd_binary import bd_executable
from harness.dolt_root import process_dolt_root

# BH_TEST_BD (the bd test lane, harness.bd_binary) counts as installed; else bd on PATH.
skip_if_no_bd = pytest.mark.skipif(bd_executable() is None, reason="bd not installed")


# Dolt ops route through a shared dolt sql-server; cap them so a contended/wedged server
# surfaces as a fast, clear test failure instead of an indefinite hang.
_DOLT_TIMEOUT = 120
_SHARED_SERVER_ENV = frozenset(
    {"BEADS_DOLT_SHARED_SERVER", "BEADS_SHARED_SERVER_DIR", "BEADS_DOLT_SERVER_PORT"}
)


def own_store_env() -> dict[str, str]:
    """Environment for ``bd`` against a fixture's OWN store: embedded, or a server-mode store
    whose ``dolt sql-server`` lives under its own ``.beads`` (``harness.server_store``).

    Strip every shared-server control so a fixture cannot accidentally inherit a caller's
    deliberate shared-server setup or its endpoint: bd then uses the store's own server (or its
    in-process engine), never the sandbox's shared-server target.
    """
    env = {key: value for key, value in os.environ.items() if key not in _SHARED_SERVER_ENV}
    # An explicit DOLT_ROOT_PATH (the per-test sandbox, or a test's own) wins; otherwise never
    # fall back to the shared $HOME/.dolt (bh-m3bp1q).
    env.setdefault("DOLT_ROOT_PATH", str(process_dolt_root()))
    return env


#: The fixtures that intentionally model bd's embedded engine use the same environment.
embedded_env = own_store_env


def owns_its_store(repo: Path) -> bool:
    """Whether ``repo``'s store is the fixture's own: embedded, or server mode with its server's
    data under ``.beads/dolt`` (``bd init --server``). A shared-server store keeps no data there."""
    metadata = repo / ".beads" / "metadata.json"
    try:
        mode = json.loads(metadata.read_text()).get("dolt_mode")
    except (OSError, json.JSONDecodeError):
        mode = None
    return mode == "embedded" or (mode == "server" and (repo / ".beads" / "dolt").is_dir())


def env_for_repo(repo: Path) -> dict[str, str]:
    """Keep a fixture's own store its own despite an available isolated server endpoint."""
    return own_store_env() if owns_its_store(repo) else dict(os.environ)


def bd(*args, cwd: Path, check=True, capture=False, actor: str = "", timeout=None):
    cmd = ["bd", "-C", str(cwd)]
    if actor:
        cmd += ["--actor", actor]
    cmd += [str(a) for a in args]
    # check is enforced HERE, not by `run`, so a captured failure reports bd's own message.
    # subprocess's CalledProcessError prints only the argv; with capture=True the diagnosis
    # ("gate is not satisfied", "unknown flag", …) lives in the captured streams and was being
    # thrown away — which is why a red harness said nothing about why it was red.
    res = run(cmd, check=False, capture=capture, timeout=timeout, env=env_for_repo(cwd))
    if check and res.returncode != 0:
        detail = "".join(s for s in (res.stdout, res.stderr) if s)
        raise AssertionError(f"bd {' '.join(map(str, args))} → {res.returncode}\n{detail}")
    return res


def bd_json(*args, cwd: Path):
    res = bd(*args, "--json", cwd=cwd, check=False, capture=True)
    if res.returncode != 0:
        return None
    try:
        return json.loads(res.stdout or "null")
    except json.JSONDecodeError:
        return None


def init_embedded(repo: Path, prefix: str):
    """Initialize an embedded-Dolt bd database in `repo`. `init` runs with cwd (not -C):
    -C requires an existing project, but init is what creates it."""
    run(
        ["bd", "init", "--prefix", prefix, "--quiet"],
        cwd=str(repo),
        check=True,
        capture=True,
        env=embedded_env(),
    )


def add_file_remote(repo: Path, remote_dir: Path, name: str = "origin"):
    """Wire a filesystem dolt remote (file://) for serverless push/pull."""
    url = f"file://{remote_dir}"
    bd("dolt", "remote", "add", name, url, cwd=repo, capture=True, timeout=_DOLT_TIMEOUT)


def push(repo: Path, name: str = "origin"):
    bd("dolt", "push", "--remote", name, cwd=repo, capture=True, timeout=_DOLT_TIMEOUT)


def pull(repo: Path, name: str = "origin"):
    bd("dolt", "pull", "--remote", name, cwd=repo, check=False, capture=True, timeout=_DOLT_TIMEOUT)


def create(repo: Path, title: str, *, type_="task", priority=2) -> str:
    """Create a bead, return its id (quick-capture emits only the id)."""
    res = bd("q", title, cwd=repo, capture=True)
    return (res.stdout or "").strip().splitlines()[-1].strip()


def create_graph(repo: Path, nodes: list[dict], edges: list[dict]) -> dict[str, str]:
    """Create an isolated fixture graph in one real-bd transaction.

    AGF tasks carry only the fields supported by ``bd create --graph``. Keeping the plan under
    ignored ``.beads`` state prevents it from entering the git history being asserted, and the
    unlink in ``finally`` leaves no benchmark-only fixture state behind on failure.
    """
    plan = repo / ".beads" / "agf-graph-plan.json"
    plan.write_text(json.dumps({"nodes": nodes, "edges": edges}))
    try:
        res = bd("create", "--graph", plan, "--json", cwd=repo, capture=True)
        payload = json.loads(res.stdout or "{}")
        ids = payload.get("ids")
        if not isinstance(ids, dict):
            raise AssertionError(f"bd create --graph returned no id map: {payload!r}")
        return {str(key): str(value) for key, value in ids.items()}
    finally:
        plan.unlink(missing_ok=True)


def dep_add(repo: Path, child: str, parent: str):
    """`child` depends on `parent` (parent blocks child)."""
    bd("dep", "add", child, parent, cwd=repo, capture=True)


def ready_ids(repo: Path) -> list[str]:
    data = bd_json("ready", "--limit", "0", cwd=repo) or []
    return [i.get("id") for i in data if i.get("id")]


def status(repo: Path, bead: str) -> dict:
    data = bd_json("show", bead, cwd=repo)
    if isinstance(data, list):
        data = data[0] if data else {}
    return data or {}


def resolve_gates(repo: Path, bead: str):
    """Approve: resolve any open gate blocking `bead` (the gate names it in its description)."""
    for g in bd_json("gate", "list", cwd=repo) or []:
        if g.get("status") == "open" and bead in (g.get("description") or ""):
            reason = ("--reason", "approved by review/test")  # what `bh work approve` writes
            bd("gate", "resolve", g["id"], *reason, cwd=repo, check=False, capture=True)


def close(repo: Path, bead: str, *, actor: str = "", reason: str = "merged"):
    """The merge owner closes the bead it just landed. `--force` is REQUIRED, not laziness: bd
    guards `close` on assignee-vs-actor ("cannot close X: assignee is A, actor is B"), and in
    every AGF flow the merger is by construction not the developer the bead is assigned to.
    The product hits the same wall and answers it in `work_logic.close_merged` (bh-r8el) by
    closing as the assignee and falling back to `--force`; the harness keeps the merger as the
    recorded actor — the audit fact it is modelling — so it takes the `--force` branch directly."""
    bd("close", bead, "--reason", reason, "--force", cwd=repo, actor=actor, capture=True)
