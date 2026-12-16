"""bh-wu4iq3: rehearse the bd 1.3.4 -> 1.4.0 store migration on COPIES of shared-server databases.

Run ONLY through ``fence.py`` (it refuses otherwise), from the checkout root::

    python3 docs/spikes/scripts/bh-wu4iq3/fence.py WORK SOURCE -- python3 -I \
        docs/spikes/scripts/bh-wu4iq3/rehearse.py --dbs bh,hq,... [--rollback-db rst]

SOURCE is a COLD copy of a shared-server data directory (one subdirectory per database), never
the live one. WORK (under /home/bees/scratch-builds/) receives the copies, a scratch
``dolt sql-server`` on 127.0.0.1 inside the fence's own network namespace, one bd workspace per
database, the logs and ``report.json``. For each database, in order:

1. copy it (``cp -a``) after checking that the WORK filesystem keeps ``--min-free-gb`` free
   once the copy and an allowance for migration growth (``--growth``) are counted;
2. read it with the PINNED bd (``--old-bd``): issue count, ready count, schema version, remotes,
   ``bh_*`` trigger count and the dirty tables of the working set. With ``--commit-dirty`` a
   dirty working set is committed with the pinned bd (``bd dolt commit``) first;
3. ``bd migrate schema --json`` with the TEST bd (``--new-bd``). On a remote-backed copy that
   first refuses (the remote-migrate gate); the copy's Dolt remotes are then removed on the
   scratch server and the migration is retried. ``--force`` / ``BD_ALLOW_*`` are never used;
4. check it with the test bd: schema version and trigger count, a second ``migrate schema``
   (must be a no-op), ``recompute-blocked``, the same counts, the head after those reads, one
   write (create + close), ``doctor``, and the pinned bd's refusal of the migrated store (a read);
5. record the size after.

``--rollback-db`` then rehearses the rollback for one database: stop the server, replace the
migrated copy with the source again, start it, and read it with the pinned bd. Every process is
stopped by its pid. No token or credential is used: the scratch server's root has no password.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

LIVE = Path("/data/bees/beads/shared-server")
SCRATCH_PARENT = "/home/bees/scratch-builds/"
GB = 1024**3
TRIGGERS = "SELECT COUNT(*) AS n FROM information_schema.triggers WHERE trigger_schema = DATABASE()"


def die(msg: str) -> None:
    sys.exit(f"rehearse: {msg}")


def refuse_unfenced(work: Path, source: Path) -> dict[str, object]:
    """The fence's guarantees, checked from inside rather than trusted."""
    if os.environ.get("MIGPREP_FENCE") != "1":
        die("run only through fence.py (MIGPREP_FENCE=1)")
    if not str(work).startswith(SCRATCH_PARENT):
        die(f"WORK must be under {SCRATCH_PARENT}")
    with socket.socket() as probe:
        probe.settimeout(2)
        if probe.connect_ex(("127.0.0.1", 3308)) == 0:
            die("127.0.0.1:3308 answers; refusing")
    if os.access(LIVE, os.W_OK) or os.access(source, os.W_OK):
        die("the live data dir or the source is writable; refusing")
    for key in ("BD_ALLOW_MIGRATE", "BD_ALLOW_REMOTE_MIGRATE"):
        if key in os.environ:
            die(f"{key} is set; refusing")
    return {
        "fence": "fence.py (bwrap: own netns, ro root, tmpfs $HOME)",
        "port_3308": "refused",
        "live_writable": False,
        "source_writable": False,
    }


def du(path: Path) -> int:
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.lstat(os.path.join(root, name)).st_size
            except OSError:
                pass
    return total


def free_bytes(path: Path) -> int:
    st = os.statvfs(path)
    return st.f_bavail * st.f_frsize


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Server:
    def __init__(self, dolt: str, work: Path, env: dict[str, str]):
        self.dolt, self.work, self.env = dolt, work, env
        self.port = free_port()
        self.data = work / "server"
        self.data.mkdir(exist_ok=True)
        self.cfg = work / "server.yaml"
        self.cfg.write_text(
            "log_level: warning\n"
            f"listener:\n  host: 127.0.0.1\n  port: {self.port}\n  max_connections: 100\n"
            f"data_dir: {self.data}\n"
        )
        self.proc: subprocess.Popen[bytes] | None = None

    def start(self) -> float:
        t0 = time.monotonic()
        log = open(self.work / "server.log", "ab")  # noqa: SIM115 - lives with the process
        self.proc = subprocess.Popen(
            [self.dolt, "sql-server", "--config", str(self.cfg)],
            cwd=self.work,
            env=self.env,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
        deadline = time.monotonic() + 600
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                die(f"scratch dolt sql-server exited rc={self.proc.returncode}; see server.log")
            with socket.socket() as s:
                s.settimeout(1)
                if s.connect_ex(("127.0.0.1", self.port)) == 0:
                    return time.monotonic() - t0
            time.sleep(0.5)
        self.stop()
        die("scratch dolt sql-server did not listen within 600 s")
        return 0.0

    def stop(self) -> float:
        t0 = time.monotonic()
        if self.proc is not None and self.proc.poll() is None:
            os.kill(self.proc.pid, signal.SIGTERM)
            try:
                self.proc.wait(timeout=180)
            except subprocess.TimeoutExpired:
                os.kill(self.proc.pid, signal.SIGKILL)
                self.proc.wait()
        self.proc = None
        return time.monotonic() - t0

    def sql(self, db: str, query: str) -> tuple[int, str]:
        done = subprocess.run(
            [
                self.dolt,
                "--host",
                "127.0.0.1",
                "--port",
                str(self.port),
                "--user",
                "root",
                "--no-tls",
                "--use-db",
                db,
                "sql",
                "-r",
                "json",
                "-q",
                query,
            ],
            cwd=self.work,
            env={**self.env, "DOLT_CLI_PASSWORD": ""},
            capture_output=True,
            text=True,
            timeout=600,
        )
        return done.returncode, (done.stdout + done.stderr).strip()


def rows(out: str) -> list[dict[str, object]]:
    try:
        return list(json.loads(out).get("rows", []))
    except (json.JSONDecodeError, AttributeError):
        return []


def workspace(work: Path, db: str, port: int) -> Path:
    ws = work / "ws" / db
    beads = ws / ".beads"
    beads.mkdir(parents=True, exist_ok=True)
    os.chmod(beads, 0o700)
    (beads / "metadata.json").write_text(
        json.dumps(
            {
                "database": "dolt",
                "backend": "dolt",
                "dolt_mode": "server",
                "dolt_database": db,
                "dolt_server_host": "127.0.0.1",
                "dolt_server_user": "root",
            }
        )
    )
    (beads / "dolt-server.port").write_text(f"{port}\n")
    # Never let bd start a server of its own in the workspace.
    (beads / "config.yaml").write_text("dolt:\n  auto-start: false\n")
    return ws


def bd(binary: str, ws: Path, env: dict[str, str], *args: str, timeout: int = 3600):
    t0 = time.monotonic()
    try:
        done = subprocess.run(
            [binary, *args], cwd=ws, env=env, capture_output=True, text=True, timeout=timeout
        )
        rc, out, err = done.returncode, done.stdout, done.stderr
    except subprocess.TimeoutExpired:
        rc, out, err = 124, "", f"timeout after {timeout}s"
    secs = round(time.monotonic() - t0, 2)
    with open(ws.parent.parent / "commands.log", "a") as log:
        log.write(
            f"$ [{ws.name}] {Path(binary).parent.name}/bd {' '.join(args)}  rc={rc} {secs}s\n"
        )
        log.write(out + err + "\n")
    return rc, out, err, secs


def noise_free(text: str) -> str:
    """bd's JSON ``error`` when there is one, else the first line that is not a warning."""
    payload = json_payload(text)
    if isinstance(payload, dict) and payload.get("error"):
        return str(payload["error"])[:300]
    for line in text.splitlines():
        if line.strip() and not line.startswith(("Warning:", "  ")):
            return line.strip()[:300]
    return ""


def json_payload(out: str) -> object:
    start = min([i for i in (out.find("{"), out.find("[")) if i >= 0], default=-1)
    if start < 0:
        return None
    try:
        return json.JSONDecoder().raw_decode(out[start:])[0]
    except json.JSONDecodeError:
        return None


def count(binary: str, ws: Path, env: dict[str, str]) -> tuple[object, float]:
    rc, out, err, secs = bd(binary, ws, env, "count", "--json")
    payload = json_payload(out)
    if rc != 0:
        return f"rc={rc}: {noise_free(err or out)}", secs
    if isinstance(payload, dict):
        return payload.get("count", payload), secs
    return payload, secs


def ready_count(binary: str, ws: Path, env: dict[str, str]) -> object:
    rc, out, err, _ = bd(binary, ws, env, "ready", "--json", "--limit", "0")
    payload = json_payload(out)
    if rc != 0:
        return f"rc={rc}: {noise_free(err or out)}"
    return len(payload) if isinstance(payload, list) else payload


def schema_version(server: Server, db: str) -> object:
    rc, out = server.sql(db, "SELECT MAX(version) AS v FROM schema_migrations")
    got = rows(out)
    return got[0].get("v") if rc == 0 and got else f"rc={rc}"


def rehearse_db(args, server: Server, env: dict[str, str], db: str) -> dict[str, object]:
    src = args.source / db
    dst = server.data / db
    rec: dict[str, object] = {"db": db}
    size = du(src)
    rec["size_bytes"] = size
    free = free_bytes(args.work)
    need = int(size * (1 + args.growth)) + args.min_free_gb * GB
    rec["free_before_copy_gb"] = round(free / GB, 2)
    if free < need:
        rec["skipped"] = (
            f"copy would leave less than {args.min_free_gb} GB free "
            f"(free {free / GB:.1f} GB, size {size / GB:.2f} GB, growth x{args.growth})"
        )
        return rec
    t0 = time.monotonic()
    subprocess.run(["cp", "-a", str(src), str(dst)], check=True)
    rec["copy_s"] = round(time.monotonic() - t0, 2)
    # The copy was taken from a stopped server; drop its stale server/lock markers if any.
    for stale in (dst / ".dolt" / "sql-server.info", dst / ".dolt" / "sql-server.lock"):
        stale.unlink(missing_ok=True)
    # A database copied into a running server's data dir is picked up on its next start.
    return rec


def check_db(args, server: Server, env: dict[str, str], rec: dict[str, object]) -> None:
    db = str(rec["db"])
    ws = workspace(args.work, db, server.port)
    old, new = args.old_bd, args.new_bd
    rc, out = server.sql(
        db, "SELECT name, SUBSTRING_INDEX(url, ':', 1) AS scheme FROM dolt_remotes"
    )
    remotes = rows(out) if rc == 0 else []
    rec["remotes"] = [f"{r.get('name')}({r.get('scheme')})" for r in remotes]
    rec["schema_before"] = schema_version(server, db)
    rc, out = server.sql(db, TRIGGERS)
    rec["triggers_before"] = rows(out)[0].get("n") if rc == 0 and rows(out) else f"rc={rc}"
    rc, out = server.sql(db, "SELECT table_name, staged, status FROM dolt_status")
    dirty = sorted({str(r.get("table_name")) for r in rows(out)}) if rc == 0 else [f"rc={rc}"]
    rec["dirty_tables_before"] = dirty
    if dirty and args.commit_dirty:
        # The runbook's pre-step, with the PINNED bd: commit the working set before migrating.
        rcc, outc, errc, secc = bd(
            old, ws, env, "dolt", "commit", "-m", "pre bd 1.4.0 migration: commit the working set"
        )
        rec["precommit_rc"], rec["precommit_s"] = rcc, secc
        if rcc != 0:
            rec["precommit_msg"] = noise_free(errc or outc)
    rec["count_before"], rec["count_before_s"] = count(old, ws, env)
    rec["ready_before"] = ready_count(old, ws, env)

    rc, out, err, secs = bd(new, ws, env, "migrate", "schema", "--json")
    rec["migrate_first_rc"] = rc
    if rc != 0:
        rec["migrate_first_msg"] = noise_free(err or out)
        if remotes:
            # The remote-migrate gate. On a scratch copy, remove the remotes (also guarantees
            # nothing can be pushed) instead of using --force / BD_ALLOW_REMOTE_MIGRATE.
            for r in remotes:
                server.sql(db, f"CALL DOLT_REMOTE('remove', '{r.get('name')}')")
            rc, out, err, secs = bd(new, ws, env, "migrate", "schema", "--json")
    rec["migrate_rc"] = rc
    rec["migrate_s"] = secs
    rec["migrate_out"] = json_payload(out) if rc == 0 else noise_free(err or out)
    if rc != 0:
        return
    rec["schema_after"] = schema_version(server, db)
    rc, out = server.sql(db, TRIGGERS)
    rec["triggers_after"] = rows(out)[0].get("n") if rc == 0 and rows(out) else f"rc={rc}"
    rc, out = server.sql(
        db,
        "SELECT COUNT(*) AS n, MIN(date) AS first, MAX(date) AS last FROM dolt_log "
        "WHERE message LIKE 'schema: apply migration%' AND date >= NOW() - INTERVAL 1 HOUR",
    )
    rec["schema_commits"] = rows(out)[0] if rc == 0 and rows(out) else f"rc={rc}"
    rc2, out2, err2, secs2 = bd(new, ws, env, "migrate", "schema", "--json")
    rec["migrate_again_rc"], rec["migrate_again_s"] = rc2, secs2
    rec["migrate_again_out"] = json_payload(out2) if rc2 == 0 else noise_free(err2 or out2)
    rc3, out3, err3, secs3 = bd(new, ws, env, "recompute-blocked", "--json")
    rec["recompute_rc"], rec["recompute_s"] = rc3, secs3
    rec["recompute_out"] = json_payload(out3) if rc3 == 0 else noise_free(err3 or out3)
    rec["count_after"], rec["count_after_s"] = count(new, ws, env)
    rec["ready_after"] = ready_count(new, ws, env)
    # Reads on 1.4.0 can write (bd wakes expired defers): record the head after them.
    rc, out = server.sql(db, "SELECT message FROM dolt_log LIMIT 3")
    rec["head_after_reads"] = [r.get("message") for r in rows(out)] if rc == 0 else f"rc={rc}"
    rc4, out4, err4, secs4 = bd(
        new, ws, env, "create", "migration rehearsal probe", "-t", "task", "--json"
    )
    created = json_payload(out4)
    probe_id = created.get("id") if isinstance(created, dict) else None
    rec["write_create_rc"], rec["write_create_s"] = rc4, secs4
    if probe_id:
        rc5, _o, e5, secs5 = bd(new, ws, env, "close", str(probe_id), "--reason", "rehearsal")
        rec["write_close_rc"], rec["write_close_s"] = rc5, secs5
    else:
        rec["write_create_msg"] = noise_free(err4 or out4)
    if args.doctor_max_bytes and int(rec["size_bytes"]) <= args.doctor_max_bytes:
        rc6, out6, err6, secs6 = bd(new, ws, env, "doctor", "--json", timeout=900)
        rec["doctor_rc"], rec["doctor_s"] = rc6, secs6
        report = json_payload(out6)
        checks = report.get("checks", []) if isinstance(report, dict) else []
        rec["doctor_not_ok"] = (
            sorted(
                f"{c.get('status')}:{c.get('name')}"
                for c in checks
                if isinstance(c, dict) and c.get("status") not in ("ok", "pass", "passed")
            )
            or noise_free(err6 or out6)[:200]
        )
    rc7, out7, err7, _s = bd(old, ws, env, "count", "--json")
    rec["old_bd_on_migrated_rc"] = rc7
    rec["old_bd_on_migrated_msg"] = noise_free(err7 or out7)
    rec["size_after_bytes"] = du(server.data / db)


def rollback(args, server: Server, env: dict[str, str], db: str) -> dict[str, object]:
    rec: dict[str, object] = {"db": db}
    rec["stop_s"] = round(server.stop(), 2)
    t0 = time.monotonic()
    shutil.rmtree(server.data / db)
    subprocess.run(["cp", "-a", str(args.source / db), str(server.data / db)], check=True)
    rec["restore_copy_s"] = round(time.monotonic() - t0, 2)
    rec["start_s"] = round(server.start(), 2)
    ws = workspace(args.work, db, server.port)
    rec["schema_after_restore"] = schema_version(server, db)
    rec["old_bd_count_after_restore"], _ = count(args.old_bd, ws, env)
    return rec


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--work", type=Path, default=Path(os.environ.get("MIGPREP_WORK", "")))
    ap.add_argument("--source", type=Path, default=Path(os.environ.get("MIGPREP_SOURCE", "")))
    ap.add_argument("--dbs", required=True, help="comma-separated database names, in order")
    ap.add_argument("--rollback-db", default="")
    ap.add_argument("--old-bd", default=str(Path.home() / ".local/bin/bd"))
    ap.add_argument("--new-bd", default=str(Path.home() / ".local/lib/beadhive/bd-test-1.4.0/bd"))
    ap.add_argument("--dolt", default=str(Path.home() / ".local/bin/dolt"))
    ap.add_argument("--min-free-gb", type=int, default=10)
    ap.add_argument("--growth", type=float, default=1.0, help="allowance: copy grows by x")
    ap.add_argument(
        "--commit-dirty",
        action="store_true",
        help="commit a dirty working set with the pinned bd before migrating",
    )
    ap.add_argument("--doctor-max-bytes", type=int, default=300 * 1024**2)
    args = ap.parse_args()
    args.work = args.work.resolve()
    args.source = args.source.resolve()
    report: dict[str, object] = {"fence": refuse_unfenced(args.work, args.source)}
    report["loadavg_start"] = Path("/proc/loadavg").read_text().split()[:3]
    report["started_utc"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

    env = {k: v for k, v in os.environ.items() if not k.startswith(("BEADS_", "BD_"))}
    env["DOLT_ROOT_PATH"] = str(args.work / "doltroot")
    env["BEADS_ACTOR"] = "migprep-rehearsal"
    Path(env["DOLT_ROOT_PATH"]).mkdir(exist_ok=True)
    for key, value in (("user.name", "migprep"), ("user.email", "migprep@example.invalid")):
        subprocess.run(
            [args.dolt, "config", "--global", "--add", key, value],
            env=env,
            capture_output=True,
            check=True,
        )
    versions = {}
    for name, binary in (("old", args.old_bd), ("new", args.new_bd), ("dolt", args.dolt)):
        done = subprocess.run(
            [binary, "version"], cwd=args.work, env=env, capture_output=True, text=True
        )
        versions[name] = done.stdout.strip().splitlines()[0] if done.stdout else done.stderr
    report["versions"] = versions
    if "1.4.0" not in str(versions["new"]) or "1.3.4" not in str(versions["old"]):
        die(f"unexpected bd versions {versions}")

    dbs = [d for d in args.dbs.split(",") if d]
    server = Server(args.dolt, args.work, env)
    results: list[dict[str, object]] = []
    try:
        for db in dbs:
            results.append(rehearse_db(args, server, env, db))
        copied = [r for r in results if "skipped" not in r]
        report["first_start_s"] = round(server.start(), 2)
        t_all = time.monotonic()
        for rec in copied:
            print(f"rehearse: {rec['db']} ({int(rec['size_bytes']) / GB:.2f} GB) ...", flush=True)
            check_db(args, server, env, rec)
            rec["free_after_gb"] = round(free_bytes(args.work) / GB, 2)
            print(
                f"rehearse: {rec['db']} migrate rc={rec.get('migrate_rc')} "
                f"{rec.get('migrate_s')} s, free {rec['free_after_gb']} GB",
                flush=True,
            )
            if free_bytes(args.work) < args.min_free_gb * GB:
                report["stopped_early"] = (
                    f"free space under {args.min_free_gb} GB after {rec['db']}"
                )
                break
        report["phase_check_total_s"] = round(time.monotonic() - t_all, 2)
        if args.rollback_db:
            report["rollback"] = rollback(args, server, env, args.rollback_db)
    finally:
        report["final_stop_s"] = round(server.stop(), 2)
        report["loadavg_end"] = Path("/proc/loadavg").read_text().split()[:3]
        report["databases"] = results
        report["min_free_gb_seen"] = round(free_bytes(args.work) / GB, 2)
        (args.work / "report.json").write_text(json.dumps(report, indent=2, default=str))
    print(json.dumps(report, indent=2, default=str))


if __name__ == "__main__":
    main()
