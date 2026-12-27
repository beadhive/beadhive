"""A read never fails on a non-writer replica holding an expired defer; the writer wakes it
(bh-h4a82k.8).

bd 1.4.0 wakes an expired DATED defer on a ready-front read (``bd ready``, ``bd list --ready``,
``GET /v0/beads/ready``, a claim): the read itself commits ``bd: wake N expired defer(s)``
(``bd serve``'s ready read does so on 1.3.4 already). The
migration rehearsal (``bh-wu4iq3`` section 5) saw it on real data and asked what happens on a
cut-over replica that is NOT the hive's writer, where that UPDATE meets the write guard.

One two-frame :class:`harness.writer_fencing.Cluster` of server-mode bd frames: ``w`` is the
writer (product fence installed, ``bh_local_ident`` = ``w``), ``r`` a pulled replica whose
``bh_local_ident`` names itself, so the guard refuses its writes. On ``w``: an open bead, an epic
with one child, and two beads deferred into the past (2020-01-01); then ``r`` pulls.

* **Every bh read on the replica** (``bh work ready`` human and ``--json``, capped and unbounded,
  ``list``, ``issue``, ``readiness``, ``schedule``; the ready and children reads both on the bd
  CLI route and on the Beads API route through a ``bd serve`` on the replica) exits 0, leaves the
  replica's head, working set and the deferred rows unchanged, and does not report the expired
  beads as ready: the 1.3.4 answer.
* **The raw bd reads** say what bd did: on 1.4.0 a CLI ready-front read tries the wake, the guard
  refuses it, and bd reports ``warning: defer-wake sweep skipped`` on stderr and answers anyway;
  ``count``, ``list``, ``show`` never try. bd 1.3.4's CLI never tries. ``bd serve``'s ready read
  tries on BOTH versions (measured): the refusal goes to the service's own log.
* **The writer still wakes**: ``bh work ready --json`` on ``w`` (CLI route, 1.4.0) and the
  ``work.ready.list`` API route (1.3.4 and 1.4.0) return the expired bead as open and leave the
  wake commit at ``w``'s head. On 1.3.4's CLI route the bead stays deferred.
* **A forwarded checkout** (the ``test_hive_forward_int`` fixtures: a TLS primary and an operator
  replica pointed at it) reads on the primary, so its ready read wakes the bead there; the
  forwarder login may not commit, so the wake waits in the primary's working set (bd says so on
  stderr) and the read still answers 0. The operator's own replica is not written.

The lane: ``just test-bd-next integration`` runs this file on the bd test binary
(``BH_TEST_BD``); the ordinary integration lane runs it on the pinned bd. Evidence and the full
matrix: ``docs/spikes/bh-h4a82k.8-bd-1-4-0-read-wake.md``.
"""

from __future__ import annotations

import contextlib
import functools
import json
import re
import shutil
import subprocess
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from typer.testing import CliRunner

import test_hive_forward_int as forward_int
from beadhive import (
    beads_routing,
    cli,
    fence_data,
    host_beads,
    registry,
    store_locator,
    work_queue,
    worktree,
)
from harness import bd_contain
from harness.bd_binary import bd_executable
from harness.beads import bd
from harness.writer_fencing import BD_SERVER, Cluster, Frame

pytestmark = [
    pytest.mark.integration,
    pytest.mark.dolt_server,
    pytest.mark.skipif(
        shutil.which("bd") is None or shutil.which("dolt") is None, reason="bd/dolt not installed"
    ),
]

PREFIX = "fx"
PAST = "2020-01-01"
ENTRY = {"provider": "github", "org": "wake", "repo": "replica", "prefix": PREFIX}
#: What a CLI ready-front read on bd 1.4.0 prints when the guard refuses its wake.
SKIPPED = "defer-wake sweep skipped"
WAKE_COMMIT = re.compile(r"^bd: wake \d+ expired defer\(s\)$")
#: The frame variables that point a bd process at that frame's own server.
FRAME_KEYS = (
    "BEADS_DOLT_SHARED_SERVER",
    "BEADS_SHARED_SERVER_DIR",
    "BEADS_DOLT_SERVER_PORT",
    "BEADS_ACTOR",
    "BD_NON_INTERACTIVE",
    "DOLT_ROOT_PATH",
    "DOLT_DISABLE_EVENT_FLUSH",
)
API_CAPABILITIES = frozenset({"ready.list", "issues.list", "issues.get"})


@functools.cache
def _bd_version() -> tuple[int, int, int]:
    out = subprocess.run(
        [bd_executable() or "bd", "version"], capture_output=True, text=True, check=True
    ).stdout
    match = re.search(r"bd version (\d+)\.(\d+)\.(\d+)", out)
    assert match, out
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


def cli_wakes() -> bool:
    """Whether a CLI ready-front read (``bd ready``, ``bd list --ready``) auto-wakes an expired
    dated defer: from 1.4.0 (measured: 1.3.4 does not, 1.4.0 does)."""
    return _bd_version() >= (1, 4, 0)


def api_wakes() -> bool:
    """Whether ``bd serve``'s ``GET /v0/beads/ready`` auto-wakes one: measured on 1.3.4 AND 1.4.0
    (the service's repository layer carries the sweep already in 1.3.4; older bds not measured)."""
    return _bd_version() >= (1, 3, 4)


@dataclass
class Replicas:
    cluster: Cluster
    writer: Frame
    replica: Frame
    deferred: tuple[str, str]
    plain: str
    epic: str
    child: str
    schema: int


def _created(frame: Frame, *args: str) -> str:
    return json.loads(frame.bd("create", *args, "-p", "2", "--json").check().stdout)["id"]


@pytest.fixture(scope="module")
def replicas(tmp_path_factory):
    root = tmp_path_factory.mktemp("read-wake") / "cluster"
    with Cluster(root, [("w", BD_SERVER), ("r", BD_SERVER)], prefix=PREFIX) as cluster:
        w, r = cluster["w"], cluster["r"]
        writer = fence_data.FenceNode(fence_data.BdServerEngine(w.hive, env=w.env))
        writer.install("w", cluster.hq.place("w").epoch)
        writer.provision_ident("w")
        plain = _created(w, "--title", "plain open", "-t", "task")
        epic = _created(w, "--title", "the epic", "-t", "epic")
        child = _created(w, "--title", "its child", "-t", "task", "--parent", epic)
        deferred = tuple(
            _created(w, "--title", f"deferred into the past {n}", "-t", "task") for n in (1, 2)
        )
        for bead in deferred:
            w.bd("defer", bead, "--until", PAST).check()  # bd warns: in the past; it is kept
        assert writer.engine.commit("fixture: seed")
        w.push().check()
        r.pull().check()
        replica = fence_data.FenceNode(fence_data.BdServerEngine(r.hive, env=r.env))
        replica.provision_ident("r")
        assert replica.writer().frame == "w" and replica.ident()[0] == "r"
        refused = r.bd("update", plain, "--notes", "a replica write")
        assert refused.returncode != 0 and "bh-guard" in refused.output, refused.output
        schema = int(r.query("SELECT MAX(version) AS v FROM schema_migrations")[0]["v"])
        yield Replicas(cluster, w, r, deferred, plain, epic, child, schema)


def _snapshot(frame: Frame, beads) -> dict:
    """Everything a wake would move: the head, the working set, the deferred rows."""
    ids = ", ".join(f"'{b}'" for b in beads)
    return {
        "head": frame.query("select hashof('HEAD') h")[0]["h"],
        "working": frame.query("select table_name from dolt_status"),
        "rows": frame.query(
            f"select id, status, defer_until from issues where id in ({ids}) order by id"
        ),
    }


def _head_message(frame: Frame) -> str:
    return frame.query("select message from dolt_log limit 1")[0]["message"]


@contextlib.contextmanager
def _serve(frame: Frame, runtime: Path):
    """One ``bd serve`` on ``frame``'s store, started with that frame's bd environment, and an
    open session over it; stopped by its recorded pid."""
    from beadhive_beads_client import BeadsSession, ExpectedContext
    from beadhive_beads_client import service as beads_service

    hive = frame.hive.resolve()
    spec = beads_service.ServiceSpec(
        workspace=f"test-store:{hive}",
        repo_root=hive,
        project_id=store_locator.project_id(hive),
        database=store_locator.server_database(hive),
        # under the containment supervisor (Linux): a killed run leaves no service or proxy
        bd_executable=bd_contain.wrap(Path(bd_executable() or "bd").resolve(), runtime),
        paths=beads_service.ServicePaths(runtime),
        start_command="tests/test_bd_read_wake_int.py",
    )
    with pytest.MonkeyPatch.context() as env:  # bd serve inherits this process's environment
        for key in FRAME_KEYS:
            if key in frame.env:
                env.setenv(key, frame.env[key])
        started = beads_service.start(spec)
    session = None
    try:
        endpoint = beads_service.resolve(spec, API_CAPABILITIES)
        expected = ExpectedContext(spec.project_id, spec.database, API_CAPABILITIES, hive)
        session = BeadsSession(endpoint, expected).open()
        yield session
    finally:
        if session is not None:
            session.close()
        with contextlib.suppress(OSError, beads_service.ServiceError):
            beads_service.stop(spec)
        if started.process is not None:
            try:
                started.process.wait(timeout=spec.stop_seconds)
            except subprocess.TimeoutExpired:
                started.process.kill()
                started.process.wait()


@pytest.fixture
def on_frame(monkeypatch):
    """Point the in-process ``bh`` at one frame: its hive is the registered one and every bd it
    runs reaches that frame's server. With ``session`` the hive's route is ``api`` (the default)
    and the Beads API reads go to that service; without, the route is ``cli`` (the bd route)."""

    def point(frame: Frame, session=None) -> None:
        for key in FRAME_KEYS:
            if key in frame.env:
                monkeypatch.setenv(key, frame.env[key])
        monkeypatch.setattr(registry, "hive_dir_for", lambda _cfg, _hive="": frame.hive)
        monkeypatch.setattr(registry, "entry_for_dir", lambda _cfg, _dir: dict(ENTRY))
        monkeypatch.setattr(registry, "hive_dir", lambda _entry: frame.hive)
        monkeypatch.setattr(worktree, "_resolve_entry", lambda _cfg, _hive: dict(ENTRY))
        if session is None:
            factory, chosen = _no_service, beads_routing.ROUTE_CLI
        else:
            factory = lambda _main, _entry: contextlib.nullcontext(session)  # noqa: E731
            chosen = beads_routing.ROUTE_API
        monkeypatch.setattr(work_queue, "session_factory", factory)
        monkeypatch.setattr(beads_routing, "route", lambda _entry, _cfg=None: chosen)

    return point


def _no_service(_main, _entry):
    raise OSError("no Beads service in this test: the CLI route")


def _bh(*args: str):
    return CliRunner().invoke(cli.app, list(args), catch_exceptions=False)


def _ids(stdout: str) -> set[str]:
    rows = json.loads(stdout)
    return {str(row.get("id")) for row in rows if isinstance(row, dict)}


#: Every ``bh`` read a dispatcher or agent runs on a hive, on the CLI route (no Beads service).
#: ``ready`` rows must never hold an expired defer on the replica.
def _bh_reads(s: Replicas) -> list[tuple[str, tuple[str, ...], str]]:
    return [
        ("work ready", ("work", "ready"), "text"),
        ("work ready --json", ("work", "ready", "--json"), "ready"),
        ("work ready --json -n 0", ("work", "ready", "--json", "-n", "0"), "ready"),
        ("work list --json", ("work", "list", "--json"), "json"),
        ("work issue --json", ("work", "issue", s.deferred[0], "--json"), "json"),
        ("work readiness --json", ("work", "readiness", s.epic, "--json"), "json"),
        ("work schedule --json", ("work", "schedule", s.epic, "--json"), "json"),
    ]


def test_every_bh_read_on_a_non_writer_replica_succeeds_and_wakes_nothing(replicas, on_frame):
    s = replicas
    on_frame(s.replica)
    before = _snapshot(s.replica, s.deferred)
    assert [row["status"] for row in before["rows"]] == ["deferred", "deferred"]
    assert s.schema >= 74 if cli_wakes() else s.schema < 74, s.schema  # 1.4.0 stores are v74
    print(f"matrix: replica schema v{s.schema}")
    for name, argv, shape in _bh_reads(s):
        res = _bh(*argv)
        assert res.exit_code == 0, f"bh {name}: {res.output}"
        if shape == "ready":
            ready = _ids(res.stdout)
            assert s.plain in ready and not ready & set(s.deferred), f"bh {name}: {ready}"
        elif shape == "json":
            json.loads(res.stdout)
        else:
            assert s.plain in res.stdout and not any(d in res.stdout for d in s.deferred)
        warned = SKIPPED in res.stderr
        if name.startswith("work ready"):  # bh passes bd's stderr through: a warning only
            assert warned == cli_wakes(), res.stderr
        if warned:
            assert cli_wakes() and "bh-guard" in res.stderr, res.stderr
        assert _snapshot(s.replica, s.deferred) == before, f"bh {name} moved the replica"
        print(f"matrix: bh {name}: exit 0, replica unchanged, wake warning on stderr: {warned}")


def test_the_api_route_reads_on_a_non_writer_replica_succeed_and_wake_nothing(
    replicas, on_frame, tmp_path
):
    s = replicas
    before = _snapshot(s.replica, s.deferred)
    with _serve(s.replica, tmp_path / "serve") as session:
        on_frame(s.replica, session)
        res = _bh("work", "ready", "--json", "-n", "0")  # unbounded: the work.ready.list route
        assert res.exit_code == 0, res.output
        ready = _ids(res.stdout)
        assert s.plain in ready and not ready & set(s.deferred), ready
        res = _bh("work", "schedule", s.epic, "--json")  # the work.issue.list children route
        assert res.exit_code == 0, res.output
        page = session.list_ready(limit=100)
        assert not {item.to_dict()["id"] for item in page.items} & set(s.deferred)
        assert session.get_issue(s.deferred[0]).to_dict()["status"] == "deferred"
    assert _snapshot(s.replica, s.deferred) == before
    log = (tmp_path / "serve" / "serve.log").read_text(errors="replace")
    warned = SKIPPED in log  # the service's refused wake goes to its own log, never the client
    assert warned == api_wakes() and (not warned or "bh-guard" in log), log[-800:]
    print(f"matrix: API ready/children/get: replica unchanged, wake warning in serve.log: {warned}")


@pytest.mark.parametrize(
    ("argv", "ready_front"),
    [
        (("ready", "--json"), True),
        (("list", "--ready", "--json"), True),
        (("--readonly", "ready", "--json"), False),
        (("count", "--json"), False),
        (("list", "--json"), False),
        (("show", "{deferred}", "--json"), False),
    ],
    ids=["ready", "list-ready", "readonly-ready", "count", "list", "show"],
)
def test_raw_bd_reads_on_the_replica_report_a_refused_wake_and_answer(replicas, argv, ready_front):
    s = replicas
    before = _snapshot(s.replica, s.deferred)
    run = s.replica.bd(*(a.format(deferred=s.deferred[0]) for a in argv))
    assert run.returncode == 0, run.output
    assert (SKIPPED in run.stderr) == (ready_front and cli_wakes()), run.stderr
    if SKIPPED in run.stderr:
        assert "bh-guard: this replica is not the bh_writer for main" in run.stderr
    if ready_front or argv[-2:] == ("ready", "--json"):
        assert not _ids(run.stdout) & set(s.deferred)
    assert _snapshot(s.replica, s.deferred) == before


def test_the_writer_still_wakes_an_expired_defer_on_its_cli_ready(replicas, on_frame):
    s = replicas
    bead = s.deferred[0]
    s.writer.bd("defer", bead, "--until", PAST).check()
    on_frame(s.writer)
    res = _bh("work", "ready", "--json")
    assert res.exit_code == 0, res.output
    row = _snapshot(s.writer, [bead])["rows"][0]
    if cli_wakes():
        assert bead in _ids(res.stdout)
        assert (row["status"], row["defer_until"]) == ("open", None)
        assert WAKE_COMMIT.match(_head_message(s.writer)), _head_message(s.writer)
        assert SKIPPED not in res.stderr
    else:  # bd 1.3.4's CLI: no auto-wake; the bead stays deferred, as on the replica
        assert bead not in _ids(res.stdout) and row["status"] == "deferred"


def test_the_writer_still_wakes_an_expired_defer_on_the_api_route(replicas, on_frame, tmp_path):
    s = replicas
    bead = s.deferred[1]
    s.writer.bd("defer", bead, "--until", PAST).check()
    with _serve(s.writer, tmp_path / "serve") as session:
        on_frame(s.writer, session)
        res = _bh("work", "ready", "--json", "-n", "0")
        assert res.exit_code == 0, res.output
    row = _snapshot(s.writer, [bead])["rows"][0]
    if api_wakes():  # 1.3.4 too: the service's ready read already wakes
        assert bead in _ids(res.stdout)
        assert (row["status"], row["defer_until"]) == ("open", None)
        assert WAKE_COMMIT.match(_head_message(s.writer)), _head_message(s.writer)
    else:
        assert bead not in _ids(res.stdout) and row["status"] == "deferred"


# ---------------------------------------------------------------------------------------------
# A forwarded checkout (option A, bh-g7dlo): bh runs its bd on the PRIMARY's server through a
# narrow forwarder login with no DOLT_COMMIT right. A forwarded ready-front read is therefore a
# read on the writer: a 1.4.0 wake there passes the guard, and its commit, like every forwarded
# write's, is refused and rides the primary's next commit.

#: The forward fixtures of ``test_hive_forward_int``, used here by name.
tls_hive = forward_int.tls_hive
operator_replica = forward_int.operator_replica


def test_a_forwarded_ready_read_wakes_on_the_primary_and_never_fails(operator_replica, tls_hive):
    from beadhive import hive_forward, host

    hive, server, pnode, local = operator_replica
    _server, _engine, ws, penv, _node = tls_hive
    made = forward_int._bd(
        ws, penv, "create", "--title", "forwarded deferred", "-t", "task", "--json"
    )
    assert made.returncode == 0, made.stdout + made.stderr
    bead = json.loads(made.stdout)["id"]
    deferred = forward_int._bd(ws, penv, "defer", bead, "--until", PAST)
    assert deferred.returncode == 0, deferred.stdout + deferred.stderr
    marker = hive_forward.repoint(
        hive.main,
        ("p", 1),
        prefix=forward_int.DB,
        self_frame=host.host_id(),
        endpoints={"p": server.endpoint("fwd-op")},
    )
    assert marker is not None and marker.state == "forwarding", marker
    head = lambda node: node.query("SELECT hashof('HEAD') AS h")[0]["h"]  # noqa: E731
    local_head, primary_head = head(local), head(pnode)

    res = _bh("work", "ready", "--json")

    assert res.exit_code == 0, res.output
    row = pnode.query(f"SELECT status, defer_until FROM issues WHERE id = '{bead}'")[0]
    dirty = {r["table_name"] for r in pnode.query("SELECT table_name FROM dolt_status")}
    if cli_wakes():  # `bh work ready --json` (capped) is the CLI route
        assert bead in _ids(res.stdout)
        assert (row["status"], row["defer_until"]) == ("open", None)
        # The forwarder may not commit: the wake waits in the primary's working set.
        assert "post-tx dolt commit failed" in res.stderr, res.stderr
        assert head(pnode) == primary_head and "issues" in dirty
    else:
        assert bead not in _ids(res.stdout) and row["status"] == "deferred"
    assert head(local) == local_head  # the forwarder's own replica is never written


# ---- opening a session wakes a due defer, so the work verbs see the bead (bh-tax7xm) -----------

_WAKE_PREFIX = "wk"
_WAKE_CONFIG = """providers: [github]
work:
  validate_cmd: "true"
  review_gate: "human"
  beads: {route: api}
  identity: {mode: agent, name: "dev/default", email: "agents@test.dev"}
managed_repos:
  - {provider: github, org: wake, repo: served, prefix: wk, kind: personal}
"""


@pytest.fixture
def served_hive(tmp_path, tmp_path_factory, monkeypatch):
    """A registered hive on its own server-mode store with its own ``bd serve``, which product
    code resolves itself."""
    from beadhive import config_store, host
    from beadhive_beads_client import service as beads_service
    from harness.server_store import store_template, stores

    template = store_template(tmp_path_factory, _WAKE_PREFIX, git_repo=True)
    main = tmp_path / "ws" / "github" / "wake" / "served"
    main.parent.mkdir(parents=True)
    config = tmp_path / "config.yaml"
    config.write_text(_WAKE_CONFIG)
    (tmp_path / "home").mkdir()
    for key, value in (
        ("GIT_WORKSPACE", str(tmp_path / "ws")),
        ("BH_CONFIG", str(config)),
        ("BH_HOME", str(tmp_path / "bh")),
        ("BH_WORKTREES", str(tmp_path / "wts")),
        ("HOME", str(tmp_path / "home")),
    ):
        monkeypatch.setenv(key, value)
    for key in ("GIT_CONFIG_GLOBAL", "XDG_CONFIG_HOME"):
        monkeypatch.delenv(key, raising=False)
    config_store.clear_load_cache()
    host.mint_if_needed()
    with stores(tmp_path) as held:
        store = held.copy_to(template, main)
        store.pin_ambient_port(monkeypatch)
        for args in (
            ("config", "user.name", "planted"),
            ("config", "user.email", "planted@test.dev"),
            ("commit", "-q", "--allow-empty", "-m", "chore: seed"),
        ):
            subprocess.run(["git", "-C", str(main), *args], check=True, timeout=60)
        runtime = tmp_path / "serve"
        spec = beads_service.ServiceSpec(
            workspace=f"test-store:{main}",
            repo_root=main.resolve(),
            project_id=store_locator.project_id(main),
            database=store_locator.server_database(main),
            bd_executable=bd_contain.wrap(Path(bd_executable() or "bd").resolve(), runtime),
            paths=beads_service.ServicePaths(runtime),
            start_command="tests/test_bd_read_wake_int.py",
        )
        monkeypatch.setattr(host_beads, "spec_for_dir", lambda *_a, **_k: spec)
        monkeypatch.chdir(main)
        started = beads_service.start(spec)
        try:
            yield main
        finally:
            with contextlib.suppress(OSError, beads_service.ServiceError):
                beads_service.stop(spec)
            if started.process is not None:
                try:
                    started.process.wait(timeout=spec.stop_seconds)
                except subprocess.TimeoutExpired:
                    started.process.kill()
                    started.process.wait()
            config_store.clear_load_cache()


def _bead(hive: Path, *args: str) -> str:
    done = bd("create", *args, "-p", "2", "--json", cwd=hive, capture=True)
    return json.loads(done.stdout)["id"]


def _snooze(hive: Path, bead: str, until: str = PAST) -> None:
    bd("defer", bead, "--until", until, cwd=hive, capture=True)
    assert _row(hive, bead)["status"] == "deferred"


def _row(hive: Path, bead: str) -> dict:
    out = json.loads(bd("show", bead, "--json", cwd=hive, capture=True).stdout)
    return out[0] if isinstance(out, list) else out


def _leases(hive: Path, bead: str) -> int:
    query = f"SELECT COUNT(*) AS n FROM leases WHERE issue_id = '{bead}'"
    out = json.loads(bd("sql", query, "--json", cwd=hive, capture=True).stdout)
    return int(out[0]["n"])


def _ok(*args: str) -> str:
    result = _bh(*args)
    assert result.exit_code == 0, result.output
    return result.stdout


def test_claim_takes_a_bead_whose_defer_is_due(served_hive):
    bead = _bead(served_hive, "--title", "snoozed", "-t", "task")
    _snooze(served_hive, bead)
    _ok("work", "claim", bead, "--as", "dev/carol")
    assert _row(served_hive, bead)["status"] == "in_progress"
    assert _leases(served_hive, bead) == 1


def test_claim_of_an_assigned_bead_whose_defer_is_due_leases_it(served_hive):
    bead = _bead(served_hive, "--title", "assigned", "-t", "task")
    _ok("work", "assign", bead, "--to", "dev/carol", "--as", "disp/lead")
    _snooze(served_hive, bead)
    _ok("work", "claim", bead, "--as", "dev/carol")
    assert _row(served_hive, bead)["status"] == "in_progress"
    assert _leases(served_hive, bead) == 1


def test_resume_takes_up_a_bead_whose_defer_is_due(served_hive):
    bead = _bead(served_hive, "--title", "bounced", "-t", "task")
    _ok("work", "claim", bead, "--as", "dev/carol")
    bd("set-state", bead, "review=changes-requested", cwd=served_hive, capture=True)
    _snooze(served_hive, bead)
    _ok("work", "resume", bead, "--as", "dev/carol")
    assert _row(served_hive, bead)["status"] == "in_progress"


def test_abandon_releases_a_bead_whose_defer_is_due(served_hive):
    bead = _bead(served_hive, "--title", "dropped", "-t", "task")
    _ok("work", "claim", bead, "--as", "dev/default")  # abandon acts as the configured seat
    _snooze(served_hive, bead)
    _ok("work", "abandon", bead)
    assert _row(served_hive, bead)["status"] == "open"


def test_the_loop_dispatches_a_snoozed_only_child(served_hive):
    epic = _bead(served_hive, "--title", "the epic", "-t", "epic")
    child = _bead(served_hive, "--title", "its only child", "-t", "task", "--parent", epic)
    _snooze(served_hive, child)
    bd("update", epic, "--status", "in_progress", cwd=served_hive, capture=True)  # started
    out = _ok("work", "loop", epic, "--as", "disp/lead", "--dry-run", "--json")
    print(f"loop: {out}")
    assert child in out and "deadlock" not in out
    assert _row(served_hive, child)["status"] == "open"


def test_intake_lists_a_report_whose_defer_is_due(served_hive):
    bead = _bead(served_hive, "--title", "a report", "-t", "task", "-l", "intake:untriaged")
    _snooze(served_hive, bead)
    assert bead in _ok("work", "intake", "--json")


@pytest.mark.parametrize(
    "kind",
    [
        ("-t", "task"),
        ("-t", "epic"),
        ("-t", "gate"),
        ("-t", "message"),
        ("-t", "task", "--ephemeral"),
        ("-t", "message", "--ephemeral"),
        ("-t", "task", "-l", "template"),
    ],
    ids=["task", "epic", "gate", "message", "wisp", "message-wisp", "template"],
)
def test_opening_a_session_wakes_a_due_defer_of_any_kind(served_hive, kind):
    """The ready read's sweep covers every kind of row, so what asks for one must see them all."""
    bead = _bead(served_hive, "--title", "snoozed", *kind)
    _snooze(served_hive, bead)
    with host_beads.resolve_session(served_hive):
        pass
    assert _row(served_hive, bead)["status"] == "open"


def test_opening_a_session_wakes_a_defer_that_fell_due_a_moment_ago(served_hive):
    """The due time is compared as an instant: neither side's time zone moves it."""
    bead = _bead(served_hive, "--title", "just due", "-t", "task")
    due = datetime.now(UTC) - timedelta(seconds=2)
    _snooze(served_hive, bead, due.strftime("%Y-%m-%dT%H:%M:%SZ"))
    with host_beads.resolve_session(served_hive):
        pass
    assert _row(served_hive, bead)["status"] == "open"


def test_opening_a_session_leaves_a_defer_that_is_not_due(served_hive):
    bead = _bead(served_hive, "--title", "later", "-t", "task")
    bd("defer", bead, "--until", "2999-01-01", cwd=served_hive, capture=True)
    with host_beads.resolve_session(served_hive):
        pass
    assert _row(served_hive, bead)["status"] == "deferred"


def test_opening_a_session_on_a_non_writer_replica_attempts_the_wake_as_before(replicas, tmp_path):
    """The replica's deferred rows are due, so opening asks for the ready read, whose wake the
    write guard refuses into the service's log: what the ready read at every opening did."""
    s = replicas
    before = _snapshot(s.replica, s.deferred)
    with _serve(s.replica, tmp_path / "serve") as session:
        log = (tmp_path / "serve" / "serve.log").read_text(errors="replace")
        assert session.context is not None
    assert (SKIPPED in log) == api_wakes(), log[-800:]
    assert _snapshot(s.replica, s.deferred) == before
