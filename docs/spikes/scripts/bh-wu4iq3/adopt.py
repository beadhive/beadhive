"""bh-wu4iq3: rehearse the multi-clone half of the migration on COPIES: one clone migrates and
publishes, the others adopt.

Run ONLY through ``fence.py`` (it refuses otherwise), from the checkout root::

    python3 docs/spikes/scripts/bh-wu4iq3/fence.py WORK SOURCE -- python3 -I \
        docs/spikes/scripts/bh-wu4iq3/adopt.py --db bh_hq

Three scratch ``dolt sql-server`` processes (A, B and C, standing for three hosts) each serve
a copy of the same database. The copies' own remotes are replaced by ONE ``file://`` remote
under WORK, so nothing can leave the fence. Then:

1. A pushes with the pinned bd, and B and C pull with the pinned bd (the "pull with the old bd
   first" step);
2. A migrates with the test bd and pushes. On a remote-backed copy the migration refuses
   (the remote-migrate gate); A's remote is removed for the migration and added back for the
   push, instead of using ``--force`` / ``BD_ALLOW_REMOTE_MIGRATE``;
3. C, still on the pinned bd, pulls the migrated remote (the forgotten host);
4. B, on the test bd, pulls; if bd refuses, ``bd bootstrap`` (bd's own "adopt" option) is
   tried.

Every step's exit code, time and message lands in ``WORK/adopt-report.json``.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import rehearse as rh  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", required=True)
    ap.add_argument("--work", type=Path, default=Path(os.environ.get("MIGPREP_WORK", "")))
    ap.add_argument("--source", type=Path, default=Path(os.environ.get("MIGPREP_SOURCE", "")))
    ap.add_argument("--old-bd", default=str(Path.home() / ".local/bin/bd"))
    ap.add_argument("--new-bd", default=str(Path.home() / ".local/lib/beadhive/bd-test-1.4.0/bd"))
    ap.add_argument("--dolt", default=str(Path.home() / ".local/bin/dolt"))
    args = ap.parse_args()
    work, source, db = args.work.resolve(), args.source.resolve(), args.db
    report: dict[str, object] = {"fence": rh.refuse_unfenced(work, source), "db": db}
    env = {k: v for k, v in os.environ.items() if not k.startswith(("BEADS_", "BD_"))}
    env["DOLT_ROOT_PATH"] = str(work / "doltroot")
    env["BEADS_ACTOR"] = "migprep-rehearsal"
    Path(env["DOLT_ROOT_PATH"]).mkdir(exist_ok=True)
    for key, value in (("user.name", "migprep"), ("user.email", "migprep@example.invalid")):
        subprocess.run(
            [args.dolt, "config", "--global", "--add", key, value],
            env=env,
            capture_output=True,
            check=True,
        )
    remote = work / "remote" / db
    remote.mkdir(parents=True, exist_ok=True)
    url = f"file://{remote}"

    clones: dict[str, tuple[rh.Server, Path]] = {}
    steps: list[dict[str, object]] = []

    def step(name: str, clone: str, binary: str, *bd_args: str) -> dict[str, object]:
        server, ws = clones[clone]
        rc, out, err, secs = rh.bd(binary, ws, env, *bd_args)
        rec = {
            "step": name,
            "clone": clone,
            "bd": "1.4.0" if binary == args.new_bd else "1.3.4",
            "args": " ".join(bd_args),
            "rc": rc,
            "s": secs,
            "msg": rh.noise_free(err or out) if rc else rh.noise_free(out + err)[:200],
            "schema": rh.schema_version(server, db),
        }
        steps.append(rec)
        print(f"adopt: {rec}", flush=True)
        return rec

    def set_remote(clone: str, present: bool) -> None:
        server, _ws = clones[clone]
        _rc, out = server.sql(db, "SELECT name FROM dolt_remotes")
        for r in rh.rows(out):
            server.sql(db, f"CALL DOLT_REMOTE('remove', '{r.get('name')}')")
        if present:
            server.sql(db, f"CALL DOLT_REMOTE('add', 'origin', '{url}')")

    try:
        for name in ("a", "b", "c"):
            cdir = work / name
            cdir.mkdir(exist_ok=True)
            server = rh.Server(args.dolt, cdir, env)
            subprocess.run(["cp", "-a", str(source / db), str(server.data / db)], check=True)
            for stale in ("sql-server.info", "sql-server.lock"):
                (server.data / db / ".dolt" / stale).unlink(missing_ok=True)
            server.start()
            ws = rh.workspace(cdir, db, server.port)
            clones[name] = (server, ws)
            set_remote(name, present=True)
            # Commit a dirty working set first (the runbook's pre-step), with the pinned bd.
            _rc, out = server.sql(db, "SELECT COUNT(*) AS n FROM dolt_status")
            if rh.rows(out) and int(rh.rows(out)[0].get("n") or 0):
                step("precommit", name, args.old_bd, "dolt", "commit", "-m", "pre-migration")
        step("publish before", "a", args.old_bd, "dolt", "push")
        step("pull with the old bd first", "b", args.old_bd, "dolt", "pull")
        step("pull with the old bd first", "c", args.old_bd, "dolt", "pull")
        step(
            "migrate (remote-backed, expect the gate)",
            "a",
            args.new_bd,
            "migrate",
            "schema",
            "--json",
        )
        set_remote("a", present=False)
        step("migrate", "a", args.new_bd, "migrate", "schema", "--json")
        set_remote("a", present=True)
        step("publish the migrated schema", "a", args.new_bd, "dolt", "push")
        step("count on the migrator", "a", args.new_bd, "count", "--json")
        step("forgotten host pulls with the old bd", "c", args.old_bd, "dolt", "pull")
        step("forgotten host reads with the old bd", "c", args.old_bd, "count", "--json")
        rec = step("adopter pulls with the test bd", "b", args.new_bd, "dolt", "pull")
        if rec["rc"] != 0 or rec["schema"] != "74":
            step("adopter bootstrap plan", "b", args.new_bd, "bootstrap", "--dry-run", "--json")
            step("adopter bootstrap", "b", args.new_bd, "bootstrap", "--yes", "--json")
        step("adopter reads with the test bd", "b", args.new_bd, "count", "--json")
        step("adopter recompute-blocked", "b", args.new_bd, "recompute-blocked", "--json")
    finally:
        for server, _ws in clones.values():
            server.stop()
        report["steps"] = steps
        (work / "adopt-report.json").write_text(json.dumps(report, indent=2, default=str))
    print(json.dumps(report, indent=2, default=str))


if __name__ == "__main__":
    main()
