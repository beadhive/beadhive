"""One Beads session per store for the length of a command (bh-yhopnq).

Everything here counts requests at a loopback HTTP server that is published the way a supervised
``bd serve`` is, so product code resolves, checks and opens it exactly as it does the real one.
Every negotiation ends with one readiness read, so that request counts the sessions.
"""

from __future__ import annotations

import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from typer.testing import CliRunner

import beadhive_core as core
from beadhive import cli, config_store, host_beads, worktree_state_adapters
from beadhive_beads_client import IndeterminateWrite
from beadhive_beads_client import service as service_module
from test_work import _git, _minted_host_identity, _wt, fakebd, hive

__all__ = ["_minted_host_identity", "fakebd", "hive"]

#: how the fake records the readiness read (``issues?assignee=bh:readiness-probe``)
PROBE = "GET readiness-probe"
NOW = "2026-12-25T00:00:00Z"


def _issue(row: dict) -> dict:
    out = {
        "id": row["id"],
        "title": row.get("title", "t"),
        "priority": 2,
        "created_at": NOW,
        "updated_at": NOW,
        "revision": row.get("revision", "rev-1"),
        "status": row.get("status") or "open",
        "assignee": row.get("assignee") or "",
        "issue_type": row.get("issue_type", "task"),
        "labels": list(row.get("labels") or []),
    }
    for key in ("description", "parent", "close_reason"):
        if row.get(key):
            out[key] = row[key]
    return out


class Server:
    """A fake ``bd serve`` over ``rows``, published in ``spec``'s slot."""

    def __init__(self, root: Path, rows: dict, *, main: Path, name: str = "one") -> None:
        self.rows = rows
        self.gates: list[dict] = []  # a gate is an issue too: approve reads it back by id
        self.requests: list[str] = []
        self.probe_ok = True
        self.project = "p"
        self.failures: dict[str, int] = {}
        self.drop: set[str] = set()
        self.token = "planted-token-1"
        directory = root / "run" / name
        directory.mkdir(parents=True)
        self.spec = service_module.ServiceSpec(
            workspace=name,
            repo_root=main,
            project_id="p",
            database="db",
            bd_executable=Path("/bin/false"),
            paths=service_module.ServicePaths(directory),
            start_command=f"bh host beads start --hive {name}",
        )
        self._httpd: ThreadingHTTPServer | None = None
        self.start()

    def start(self) -> None:
        server = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"

            def log_message(self, *_args: object) -> None:
                return

            def _answer(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length)) if length else None
                url = urlsplit(self.path)
                path = url.path
                if parse_qs(url.query).get("assignee") == ["bh:readiness-probe"]:
                    path = "readiness-probe"
                key = f"{self.command} {path}"
                server.requests.append(key)
                if key in server.drop:  # received, never answered
                    self.close_connection = True
                    return
                status, payload = server.answer(key, path, body, self.headers.get("Authorization"))
                data = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_PATCH = do_POST = _answer

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self._httpd.serve_forever, daemon=True).start()
        self.publish()

    def publish(self) -> None:
        self.spec.paths.token.write_text(self.token + "\n")
        assert self._httpd is not None
        service_module.write_record(
            self.spec.paths,
            service_module.EndpointRecord(
                schema=1,
                workspace=self.spec.workspace,
                address="127.0.0.1",
                port=self._httpd.server_address[1],
                token_file=str(self.spec.paths.token),
                project_id="p",
                database="db",
                repo_root=str(self.spec.repo_root),
                bd_executable="/bin/false",
                bd_version="1.3.4",
                pid=os.getpid(),
                process_start=service_module.process_start_token(os.getpid()),
                supervisor="manual",
                supervisor_pid=None,
                started_at=NOW,
            ),
        )

    def stop(self) -> None:
        assert self._httpd is not None
        self._httpd.shutdown()
        self._httpd.server_close()

    def restart(self, token: str) -> None:
        self.stop()
        self.token = token
        self.start()

    def answer(self, key: str, path: str, body: dict | None, auth: str | None):
        def problem(status: int, code: str):
            return status, {"status": status, "title": code, "code": code, "request_id": "r"}

        if path == "/healthz":
            return 200, {"status": "ok"}
        if auth != f"Bearer {self.token}":
            return problem(401, "unauthorized")
        if path == "/v0/beads/context":
            return 200, {
                "api_version": "v0",
                "bd_version": "1.3.4",
                "schema_version": 1,
                "backend": "dolt",
                "dolt_mode": "server",
                "database": "db",
                "project_id": self.project,
                "capabilities": sorted(core.LIFECYCLE_CAPABILITIES | core.REVIEW_CAPABILITIES),
            }
        if path == "readiness-probe":
            if not self.probe_ok:
                return problem(500, "internal")
            return 200, {"items": [], "has_more": False}
        if self.failures.get(key):
            self.failures[key] -= 1
            return problem(500, "internal")
        if key.startswith("POST") and path.endswith("/comments"):
            return 200, {
                "id": "c-1",
                "issue_id": "mr-7",
                "author": "a",
                "text": "t",
                "created_at": NOW,
            }
        if path == "/v0/beads/issues":
            return 200, {"items": [], "has_more": False}
        bead = path.rsplit("/", 1)[-1]
        row = self.rows.get(bead) or next((g for g in self.gates if g["id"] == bead), None)
        if row is None:
            return problem(404, "not_found")
        if key.startswith("PATCH"):
            patch = dict((body or {}).get("patch") or {})
            row.update({k: v for k, v in patch.items() if k in ("assignee", "status")})
            return 200, {"issue": _issue(row), "changed": True, "revision": "rev-2"}
        return 200, _issue(row)


@pytest.fixture
def served(hive, fakebd, monkeypatch, tmp_path):
    """The hive's service, resolved by product code through its own endpoint record."""
    server = Server(tmp_path, fakebd.beads, main=hive.main)
    server.gates = fakebd.gates
    monkeypatch.setattr(host_beads, "spec_for_dir", lambda *_a, **_k: server.spec)
    yield server
    server.stop()


def _work(*args: str):
    return CliRunner().invoke(cli.app, ["work", *args, "--hive", "myrepo"])


def _api_only(hive) -> None:
    """The fixture hive runs ``api+cli-fallback``; this takes the fallback away."""
    text = hive.cfg_path.read_text()
    assert 'route: "api+cli-fallback"' in text
    hive.cfg_path.write_text(text.replace('route: "api+cli-fallback"', "route: api"))
    config_store.clear_load_cache()


def _seed_child(fakebd) -> str:
    fakebd.seed("mr-1", title="epic", issue_type="epic")
    fakebd.seed("mr-1.1", title="child", parent="mr-1")
    return "mr-1.1"


def _seed_alone(fakebd) -> str:
    fakebd.seed("mr-7", title="t")
    return "mr-7"


# ---- one session per command -----------------------------------------------------------------


@pytest.mark.parametrize("seed", [_seed_child, _seed_alone], ids=["child", "standalone"])
@pytest.mark.parametrize(
    "verb",
    [
        pytest.param(("assign", "--to", "dev/carol", "--as", "disp/lead"), id="assign"),
        pytest.param(("claim", "--as", "dev/carol"), id="claim"),
    ],
)
def test_assign_and_claim_negotiate_once(hive, fakebd, served, seed, verb):
    bead = seed(fakebd)

    result = _work(verb[0], bead, *verb[1:])

    assert result.exit_code == 0, result.output
    assert served.requests.count(PROBE) == 1
    assert served.requests.count("GET /v0/beads/context") == 1


def test_resume_submit_approve_and_bounce_negotiate_once(hive, fakebd, served):
    bead = _seed_alone(fakebd)
    assert _work("claim", bead, "--as", "dev/carol").exit_code == 0
    (_wt(hive, bead) / "f.txt").write_text("x\n")
    _git("add", "f.txt", cwd=_wt(hive, bead))
    _git("commit", "-m", "feat: x", cwd=_wt(hive, bead))

    def probe_requests(*args: str) -> int:
        served.requests.clear()
        result = _work(*args)
        assert result.exit_code == 0, result.output
        return served.requests.count(PROBE)

    assert probe_requests("submit", bead, "--as", "dev/carol") == 1
    assert probe_requests("bounce", bead, "-m", "again", "--as", "disp/lead") == 1
    assert probe_requests("resume", bead, "--as", "dev/carol") == 1
    assert probe_requests("submit", bead, "--as", "dev/carol") == 1
    assert probe_requests("approve", bead, "--as", "disp/lead") == 1


def test_two_stores_get_one_session_each_and_never_share(served, hive, tmp_path, monkeypatch):
    other_main = tmp_path / "other"
    other = Server(tmp_path, {"oo-1": {"id": "oo-1"}}, main=other_main, name="two")
    specs = {hive.main: served.spec, other_main: other.spec}
    monkeypatch.setattr(host_beads, "spec_for_dir", lambda main, **_k: specs[Path(main)])
    served.rows["mr-7"] = {"id": "mr-7"}
    try:
        with host_beads.command_sessions():
            for _ in range(3):
                with host_beads.resolve_session(hive.main) as first:
                    assert first.get_issue("mr-7").id == "mr-7"
                with host_beads.resolve_session(other_main) as second:
                    assert second.get_issue("oo-1").id == "oo-1"
                assert first is not second
    finally:
        other.stop()

    assert served.requests.count(PROBE) == other.requests.count(PROBE) == 1
    assert not any("oo-1" in line for line in served.requests)
    assert not any("mr-7" in line for line in other.requests)


def test_a_second_read_sees_what_someone_else_changed(served, hive):
    served.rows["mr-1"] = {"id": "mr-1", "status": "open"}
    lookup = worktree_state_adapters.BEAD_STATE_LOOKUP
    with host_beads.command_sessions():
        assert lookup.show("mr-1", hive.main)["status"] == "open"
        served.rows["mr-1"]["status"] = "closed"
        assert lookup.show("mr-1", hive.main)["status"] == "closed"

    assert served.requests.count(PROBE) == 1
    assert served.requests.count("GET /v0/beads/issues/mr-1") == 2


# ---- refusals are what they were --------------------------------------------------------------


def _stale(server: Server) -> None:
    service_module.mark_stale(server.spec.paths, pid=os.getpid(), reason="stopped")


def _wrong_token(server: Server) -> None:
    server.spec.paths.token.write_text("planted-token-wrong\n")


def _empty_token(server: Server) -> None:
    server.spec.paths.token.write_text("\n")


def _wrong_identity(server: Server) -> None:
    server.project = "someone-else"


def _cannot_query(server: Server) -> None:
    server.probe_ok = False


@pytest.mark.parametrize(
    "breaking", [_stale, _wrong_token, _empty_token, _wrong_identity, _cannot_query]
)
def test_a_refused_session_says_what_the_full_probe_says(served, hive, breaking):
    breaking(served)
    with pytest.raises(service_module.ServiceUnavailable) as probed:
        service_module.resolve(served.spec)

    with host_beads.command_sessions():
        with pytest.raises(service_module.ServiceUnavailable) as opened:
            with host_beads.resolve_session(hive.main):
                pass

    assert str(opened.value) == str(probed.value)
    assert opened.value.state == probed.value.state


def test_a_service_that_cannot_answer_queries_refuses_under_api(hive, fakebd, served):
    bead = _seed_alone(fakebd)
    served.probe_ok = False
    _api_only(hive)

    result = _work("assign", bead, "--to", "dev/carol", "--as", "disp/lead")

    assert result.exit_code == 1
    assert "no capable Beads session" in result.output
    assert "unready: Beads service did not become ready" in result.output
    assert not fakebd.beads[bead]["assignee"]


def test_a_service_that_cannot_answer_queries_falls_back_to_bd(hive, fakebd, served):
    bead = _seed_child(fakebd)
    served.probe_ok = False

    result = _work("assign", bead, "--to", "dev/carol", "--as", "disp/lead")

    assert result.exit_code == 0, result.output
    assert fakebd.beads[bead]["assignee"] == "dev/carol"
    assert not [line for line in served.requests if "/issues" in line]


# ---- restarts, rotation and failures mid-command ----------------------------------------------


@pytest.mark.parametrize("restart", [True, False], ids=["restart", "token-only"])
def test_a_restart_or_rotation_between_reads_gets_a_new_session(served, hive, restart):
    served.rows["mr-1"] = {"id": "mr-1"}
    lookup = worktree_state_adapters.BEAD_STATE_LOOKUP
    with host_beads.command_sessions():
        assert lookup.show("mr-1", hive.main)["id"] == "mr-1"
        if restart:
            served.restart("planted-token-2")
        else:
            served.token = "planted-token-2"
            served.publish()
        assert lookup.show("mr-1", hive.main)["id"] == "mr-1"

    assert served.requests.count(PROBE) == 2


def test_a_read_that_fails_on_the_shared_session_negotiates_afresh_once(served, hive):
    served.rows["mr-1"] = {"id": "mr-1"}
    lookup = worktree_state_adapters.BEAD_STATE_LOOKUP
    with host_beads.command_sessions():
        lookup.show("mr-1", hive.main)
        served.failures["GET /v0/beads/issues/mr-1"] = 1
        assert lookup.show("mr-1", hive.main)["id"] == "mr-1"
        assert served.requests.count(PROBE) == 2

        served.failures["GET /v0/beads/issues/mr-1"] = 2  # and never a third attempt
        with pytest.raises(RuntimeError):
            lookup.show("mr-1", hive.main)

    assert served.requests.count("GET /v0/beads/issues/mr-1") == 5


def test_a_service_that_stops_answering_queries_mid_command_falls_back(served, hive, fakebd):
    fakebd.seed("mr-1", title="from bd")
    served.rows = fakebd.beads
    lookup = worktree_state_adapters.BEAD_STATE_LOOKUP
    with host_beads.command_sessions():
        lookup.show("mr-1", hive.main)
        served.probe_ok = False
        served.failures["GET /v0/beads/issues/mr-1"] = 1
        assert lookup.show("mr-1", hive.main)["title"] == "from bd"

    assert [args for _actor, args in fakebd.calls if args[:2] == ["show", "mr-1"]]


def test_a_write_whose_reply_is_lost_is_sent_once(served, hive):
    from bd_api_v0_client.models import UpdateIssueRequest

    served.rows["mr-1"] = {"id": "mr-1"}
    served.drop.add("PATCH /v0/beads/issues/mr-1")
    with host_beads.command_sessions():
        with host_beads.resolve_session(hive.main) as session:
            with pytest.raises(IndeterminateWrite, match="outcome unknown"):
                session.update_issue(
                    "mr-1", UpdateIssueRequest.from_dict({"actor": "a", "patch": {}})
                )

    assert served.requests.count("PATCH /v0/beads/issues/mr-1") == 1


# ---- nothing is held beyond the command -------------------------------------------------------


def test_outside_a_command_every_caller_opens_and_closes_its_own(served, hive):
    """The host daemon and every other caller never enters a command scope."""
    for _ in range(3):
        with host_beads.resolve_session(hive.main) as session:
            pass
        assert session.context is None

    assert served.requests.count(PROBE) == 3


def test_the_command_closes_its_sessions_and_the_next_one_negotiates(served, hive):
    for expected in (1, 2):
        with host_beads.command_sessions():
            with host_beads.command_sessions():  # a nested verb joins the outer command
                with host_beads.resolve_session(hive.main) as session:
                    pass
            assert session.context is not None
        assert session.context is None
        assert served.requests.count(PROBE) == expected


def test_another_thread_does_not_share_the_commands_session(served, hive):
    seen: list[object] = []

    def elsewhere() -> None:
        with host_beads.resolve_session(hive.main) as other:
            seen.append(other)

    with host_beads.command_sessions():
        with host_beads.resolve_session(hive.main) as mine:
            pass
        worker = threading.Thread(target=elsewhere)
        worker.start()
        worker.join()

    assert seen[0] is not mine
    assert served.requests.count(PROBE) == 2


def test_negotiation_keeps_the_probe_deadline_and_reads_keep_theirs(served, hive):
    session = host_beads.resolve_session(hive.main)
    assert session.endpoint.timeout_seconds == served.spec.probe_seconds
    with session:
        assert session._http is not None
        assert session._http.timeout.read == served.spec.request_seconds
