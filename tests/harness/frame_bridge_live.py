"""Child-owned real-process proof for the authenticated Frame Bridge path."""

from __future__ import annotations

import json
import os
import select
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager, suppress
from pathlib import Path
from queue import SimpleQueue
from typing import IO, BinaryIO

import httpx
from cryptography.hazmat.primitives.asymmetric import rsa
from joserfc import jwt
from joserfc.jwk import RSAKey
from joserfc.jws import JWSRegistry

from beadhive import daemon_auth, host
from beadhive import run as bh_run
from beadhive.daemon_contract import AuthScope

DAEMON_ORIGIN = "http://127.0.0.1:8420"
BRIDGE_ORIGIN = "http://127.0.0.1:8787"
GATEWAY_HOST = "gateway-dev.beadhive.cloud"
APP_ORIGIN = "https://app-dev.beadhive.cloud"
ISSUER = "https://rapid-snail-6758.clerk.accounts.dev"
AUDIENCE = "beadhive-gateway-dev"
SUBJECT = "user_dev_demo"
HIVE_ID = "github/beadhive/beadhive"
DEFAULT_TEST_BUDGET_SECONDS = 900.0
RESNAPSHOT_EVENT = ["event: resnapshot-required", 'data: {"schemaVersion":1}', ""]
CONTROL_EVENT = "control event"
STALE_CURSOR = "HTTP 409"
RESUMED = "SSE delivery and reconnect"
RECOVERED = "SSE delivery and reconnect by resnapshot after {}"


def setup_budget_seconds(env: dict[str, str] | None = None) -> float:
    """Upper bound for one setup subprocess (``bd init``, ``git``), from the shared test budget.

    The whole test already runs under the ``BH_TEST_TIMEOUT_SECONDS`` watchdog, so a single setup
    step may use that budget instead of a fixed number that a loaded runner can exceed.
    """
    raw = (env if env is not None else os.environ).get("BH_TEST_TIMEOUT_SECONDS", "")
    try:
        value = float(raw)
    except ValueError:
        return DEFAULT_TEST_BUDGET_SECONDS
    return value if value > 0 else DEFAULT_TEST_BUDGET_SECONDS


def _run(*argv: str, cwd: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    budget = setup_budget_seconds(env)
    try:
        return subprocess.run(
            argv,
            cwd=cwd,
            env=env,
            text=True,
            capture_output=True,
            check=True,
            timeout=budget,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(
            f"setup step {' '.join(argv[:3])!r} exceeded the shared test budget of "
            f"{budget:g}s (BH_TEST_TIMEOUT_SECONDS); the host is overloaded or the step hung"
        ) from exc


def _phase(message: str) -> None:
    """Name the wait about to start: the backstop's report of a hung run ends with this line."""
    print(f"frame bridge live: {message}", file=sys.stderr, flush=True)


def _stop(process: subprocess.Popen[bytes]) -> None:
    """Ask for a graceful exit and wait for it."""
    _phase(f"stopping pid {process.pid}")
    os.killpg(process.pid, signal.SIGTERM)
    process.wait()


def _discard(process: subprocess.Popen[bytes] | None) -> None:
    """After a failure: leave nothing running, without waiting on a graceful exit."""
    if process is not None and process.poll() is None:
        os.killpg(process.pid, signal.SIGKILL)
        process.wait()


def _await_daemon_listening(process: subprocess.Popen[bytes], log: BinaryIO) -> threading.Thread:
    """Block until the daemon logs that it listens, or fail when its output ends first.

    The daemon publishes readiness while its application starts, before it listens, so the
    listening line implies both. Returns the thread that keeps copying its output to *log*.
    """
    _phase("waiting for the host daemon to listen")
    assert process.stdout is not None
    for line in process.stdout:
        log.write(line)
        if b"Uvicorn running on" in line:
            pump = threading.Thread(target=log.writelines, args=(process.stdout,), daemon=True)
            pump.start()
            return pump
    raise AssertionError(f"host daemon exited {process.wait()} before it listened")


class _BridgeStart:
    """One bridge process, observed by its ``sd_notify`` readiness message or its exit.

    Neither wait has a deadline: a bridge that is merely slow gets there, and one that dies is
    seen dying. The socket is abstract, so it belongs to this test's network namespace and
    leaves no file; each start has its own, so an earlier bridge cannot answer for a later one.
    """

    def __init__(self, executable: Path, *, cwd: Path, env: dict[str, str], log: BinaryIO) -> None:
        self._ready = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        self._ready.bind("")
        address = "@" + self._ready.getsockname()[1:].decode("ascii")
        self.process = _start(executable, cwd=cwd, env={**env, "NOTIFY_SOCKET": address}, out=log)

    def _became_ready(self) -> bool:
        exited = os.pidfd_open(self.process.pid)
        try:
            readable, _, _ = select.select([self._ready, exited], [], [])
            return self._ready in readable and self._ready.recv(64) == b"READY=1"
        finally:
            os.close(exited)
            self._ready.close()

    def await_ready(self) -> None:
        _phase(f"waiting for bridge pid {self.process.pid} to report ready")
        if not self._became_ready():
            raise AssertionError(f"Frame Bridge exited {self.process.wait()} before it was ready")

    def await_refusal(self) -> None:
        _phase(f"waiting for bridge pid {self.process.pid} to refuse to start")
        if self._became_ready():
            raise AssertionError("Frame Bridge started without a usable daemon credential")
        assert self.process.wait() != 0


def _new_caller_credentials(credentials: Path) -> str:
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private_key = RSAKey.import_key(private)
    public_key = RSAKey.import_key(private.public_key())
    jwk = public_key.as_dict()
    jwk.update({"kid": "development-test", "use": "sig", "alg": "RS256"})
    jwks = credentials / "clerk-jwks.json"
    subjects = credentials / "authorized-subjects.json"
    jwks.write_text(json.dumps({"keys": [jwk]}), encoding="utf-8")
    subjects.write_text(json.dumps([SUBJECT]), encoding="utf-8")
    jwks.chmod(0o600)
    subjects.chmod(0o600)
    token = jwt.encode(
        {"alg": "RS256", "kid": "development-test"},
        {
            "iss": ISSUER,
            "aud": AUDIENCE,
            "sub": SUBJECT,
            "exp": int(time.time()) + 300,
        },
        private_key,
        registry=JWSRegistry(algorithms=["RS256"], strict_check_header=False),
    )
    return token


def _seed_hive(workspace: Path, env: dict[str, str]) -> Path:
    hive = workspace / HIVE_ID
    hive.mkdir(parents=True)
    _run("git", "init", "-q", cwd=hive, env=env)
    _run("git", "config", "user.name", "Frame Bridge Test", cwd=hive, env=env)
    _run(
        "git",
        "config",
        "user.email",
        "frame-bridge-test@example.invalid",
        cwd=hive,
        env=env,
    )
    _run(
        "bd",
        "init",
        "--non-interactive",
        "--prefix",
        "bh",
        "--skip-agents",
        "--skip-hooks",
        cwd=hive,
        env=env,
    )
    _run("bd", "create", "Frame Bridge seed", "--type", "task", cwd=hive, env=env)
    return hive


def _write_daemon_config(home: Path, verifier: Path) -> None:
    config = {
        "schema_version": 1,
        "providers": ["github"],
        "managed_repos": [
            {
                "provider": "github",
                "org": "beadhive",
                "repo": "beadhive",
                "prefix": "bh",
                "kind": "org-native",
            }
        ],
        "exclude": {"orgs": [], "repos": []},
        "otel": {"enabled": False, "protocol": "grpc"},
        "host": {
            "daemon": {
                "enabled": True,
                "bind": "127.0.0.1",
                "port": 8420,
                "auth": {"credential_file": str(verifier)},
                "http": {"allowed_hosts": ["127.0.0.1"]},
                # graceful_seconds keeps its production default: the daemon also bounds each
                # `bd export` by 0.6 of it, and a small value here times out exports under load.
                "shutdown": {
                    "request_drain_seconds": 2,
                    "telemetry_flush_seconds": 1,
                },
            }
        },
    }
    (home / "config.yaml").write_text(json.dumps(config), encoding="utf-8")


def _start(
    executable: Path, *, cwd: Path, env: dict[str, str], out: IO[bytes] | int
) -> subprocess.Popen[bytes]:
    return subprocess.Popen(
        [str(executable)],
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=out,
        stderr=subprocess.STDOUT,
        # Its own process group, ended with this harness however the harness ends.
        preexec_fn=bh_run._die_with_parent,
    )


class _ResnapshotRequired(AssertionError):
    """The bridge asked for a resnapshot: legal on a reconnect, a failure anywhere else."""

    def __init__(self, answer: str, problem: str) -> None:
        super().__init__(problem)
        self.answer = answer


class _EventLines:
    """The lines of one open event stream, whose end can be awaited along with other things."""

    def __init__(self, response: httpx.Response) -> None:
        self._response = response
        self._lines = response.iter_lines()
        self._reader: threading.Thread | None = None
        self.failure: Exception | None = None

    def __iter__(self) -> Iterator[str]:
        return self

    def __next__(self) -> str:
        return next(self._lines)

    def watch(self) -> int:
        """Read ahead on a thread; return a descriptor that is readable once the reading is over.

        Only a reader sees the end: the bridge ends the response, not the connection.
        """
        received: SimpleQueue[str | None] = SimpleQueue()
        over, finish = os.pipe()

        def read_ahead(lines: Iterator[str]) -> None:
            try:
                for line in lines:
                    received.put(line)
            except Exception as exc:
                self.failure = exc
            finally:
                received.put(None)
                os.close(finish)

        def replay() -> Iterator[str]:
            yield from iter(received.get, None)
            if self.failure is not None:
                raise self.failure

        self._reader = threading.Thread(target=read_ahead, args=(self._lines,), daemon=True)
        self._lines = replay()
        self._reader.start()
        return over

    def close(self) -> None:
        """Hang up on a reader that is still reading: closing its socket would not wake it."""
        if self._reader is not None and self._reader.is_alive():
            connection = self._response.extensions["network_stream"].get_extra_info("socket")
            with suppress(OSError):  # the reader finished, and closed it, just now
                connection.shutdown(socket.SHUT_RDWR)
            self._reader.join()


@contextmanager
def _open_events(
    client: httpx.Client, *, cursor: str, headers: dict[str, str], diagnose: Callable[[], str]
) -> Iterator[_EventLines]:
    """Open the event stream at *cursor* and yield its lines."""
    with client.stream(
        "GET",
        "/v1/instances/dev/demo/events",
        params={"cursor": cursor},
        headers=headers,
    ) as response:
        if response.status_code != 200:
            response.read()
            problem = f"unexpected SSE status {response.status_code}: {response.text}\n{diagnose()}"
            if response.status_code == 409 and '"code":"resnapshot_required"' in response.text:
                raise _ResnapshotRequired(STALE_CURSOR, problem)
            raise AssertionError(problem)
        _phase("SSE stream open")
        with closing(_EventLines(response)) as lines:
            yield lines


def _next_invalidation(lines: Iterator[str], diagnose: Callable[[], str]) -> str:
    """The id of the stream's next event, which must be an invalidation.

    The bridge closes the stream after asking for a resnapshot (docs/FRAME_BRIDGE_V1.md, event
    replay). That close is read too: it is the signal that the subject's stream slot is free.
    """
    _phase("waiting for the stream's next event")
    carried: list[str] = []
    for line in lines:
        carried.append(line[:400])
        if not line and carried[0] != RESNAPSHOT_EVENT[0]:
            break
    if carried[1:2] == ["event: snapshot-invalidated"] and carried[0].startswith("id: "):
        return carried[0].removeprefix("id: ")
    problem = f"Frame Bridge SSE carried no invalidation; it carried {carried!r}\n{diagnose()}"
    if carried == RESNAPSHOT_EVENT:
        raise _ResnapshotRequired(CONTROL_EVENT, problem)
    raise AssertionError(problem)


def _read_one_sse_event(
    client: httpx.Client,
    *,
    cursor: str,
    headers: dict[str, str],
    mutate: Callable[[_EventLines], object],
    diagnose: Callable[[], str],
) -> str:
    """Open the stream, mutate, and return the first invalidation's id.

    The invalidation is awaited on the stream itself: the mutation runs only after the bridge
    has answered 200, which it does only once its daemon subscription is open, and nothing here
    waits on time. A failure reports what the stream carried and the processes' log tails,
    because the bridge's middleware turns an error inside the stream into a clean end.
    """
    with _open_events(client, cursor=cursor, headers=headers, diagnose=diagnose) as lines:
        mutate(lines)
        return _next_invalidation(lines, diagnose)


def _assert_next(cursor: str, previous: str) -> None:
    """Strict resume: the same producer epoch, exactly one sequence further."""
    epoch, sequence = previous.rsplit(":", 1)
    expected = f"{epoch}:{int(sequence) + 1}"
    assert cursor == expected, f"{cursor} does not resume {previous}; expected {expected}"


def _resnapshot(
    client: httpx.Client,
    *,
    cursor: str,
    headers: dict[str, str],
    diagnose: Callable[[], str],
) -> tuple[str, list[str]]:
    """A snapshot's cursor and titles; its epoch must differ from that of the refused *cursor*."""
    _phase("waiting for the resnapshot")
    response = client.get("/v1/instances/dev/demo/snapshot", headers=headers)
    assert response.status_code == 200, (
        f"resnapshot answered {response.status_code}: {response.text}\n{diagnose()}"
    )
    snapshot = response.json()["snapshot"]
    base = snapshot["eventCursor"]
    assert base.rsplit(":", 1)[0] != cursor.rsplit(":", 1)[0], (
        f"resnapshot required within one producer epoch: {cursor} then {base}"
    )
    return base, [item["title"] for item in snapshot["workItems"]]


def _reconnect(
    client: httpx.Client,
    *,
    cursor: str,
    headers: dict[str, str],
    create: Callable[[str], object],
    diagnose: Callable[[], str],
    interrupt: Callable[[_EventLines], object] | None = None,
) -> tuple[str, str]:
    """Reconnect at *cursor*; return how delivery went on (a coverage name) and the last cursor.

    Normally the stream resumes: event two is the next sequence of the same epoch. When the daemon
    could not prove continuity (one failed ``bd export`` is enough) it starts a new epoch, and the
    bridge legally asks for a resnapshot, once. Then the protocol's own recovery is the proof: a
    snapshot of the new epoch that holds event two, and event three delivered from its cursor.
    *interrupt* may provoke that on the open stream, before event two.
    """

    def mutate(lines: _EventLines) -> None:
        if interrupt is not None:
            interrupt(lines)
        create("Frame Bridge event two")

    try:
        second = _read_one_sse_event(
            client,
            cursor=cursor,
            headers=headers,
            mutate=mutate,
            diagnose=diagnose,
        )
    except _ResnapshotRequired as required:
        answer = required.answer
    else:
        _assert_next(second, cursor)
        return RESUMED, second

    if answer == STALE_CURSOR:  # refused before the stream opened, so event two is still owed
        create("Frame Bridge event two")
    base, titles = _resnapshot(client, cursor=cursor, headers=headers, diagnose=diagnose)
    with _open_events(client, cursor=base, headers=headers, diagnose=diagnose) as lines:
        if "Frame Bridge event two" not in titles:
            # The daemon may answer from an export up to one poll interval old, taken before event
            # two: then event two is the next event after that snapshot, and a newer one has it.
            arrived = _next_invalidation(lines, diagnose)
            _assert_next(arrived, base)
            base = arrived
            _, titles = _resnapshot(client, cursor=cursor, headers=headers, diagnose=diagnose)
        assert "Frame Bridge event two" in titles, f"resnapshot lacks event two: {titles}"
        create("Frame Bridge event three")
        third = _next_invalidation(lines, diagnose)
    _assert_next(third, base)
    return RECOVERED.format(answer), third


def _export_fault(directory: Path, env: dict[str, str]) -> Callable[..., None]:
    """Put a ``bd`` shim on *env*'s PATH; return a call that fails the daemon's next export.

    The call returns once that export has taken the fault. It waits on a FIFO only the shim writes,
    never on time; the daemon polls, and so exports, for as long as an event stream is open. It
    takes that stream and the processes that keep it so, and fails when one of them ends first.
    """
    bd = shutil.which("bd", path=env["PATH"])
    assert bd is not None
    armed, failed, shim = directory / "armed", directory / "failed", directory / "bd"
    directory.mkdir()
    os.mkfifo(failed)
    shim.write_text(
        "#!/bin/sh\n"
        'case " $* " in *" export "*)\n'
        f"  rm '{armed}' 2>/dev/null && echo >'{failed}' && exit 1 ;;\n"
        "esac\n"
        f"exec '{bd}' \"$@\"\n",
        encoding="utf-8",
    )
    shim.chmod(0o755)
    env["PATH"] = f"{directory}{os.pathsep}{env['PATH']}"

    def fail_next_export(events: _EventLines, **owed_by: subprocess.Popen[bytes]) -> None:
        _phase("waiting for the daemon's next export to take the fault")
        armed.touch()
        ends = {os.pidfd_open(owed.pid): f"the {name} exited" for name, owed in owed_by.items()}
        over = events.watch()
        try:
            with failed.open("r+b", buffering=0) as taken:  # r+: opening does not wait for the shim
                ended, _, _ = select.select([taken, over, *ends], [], [])
                # The fault itself ends the stream, so look for it again: it was there first.
                if not select.select([taken], [], [], 0)[0]:
                    ends[over] = f"the event stream {'failed' if events.failure else 'ended'}"
                    causes = " and ".join(ends[end] for end in ended)
                    problem = f"{causes} before an export took the fault"
                    raise AssertionError(problem) from events.failure
                taken.read(1)
        finally:
            for descriptor in {over, *ends}:
                os.close(descriptor)

    return fail_next_export


def _log_tails(logs: Path, secrets: tuple[str, ...], *, lines: int = 80) -> str:
    """The last *lines* of every process log, with the test's own credentials masked."""
    parts = []
    for path in sorted(logs.glob("*.log")):
        text = path.read_text(encoding="utf-8", errors="replace")
        for secret in secrets:
            text = text.replace(secret, "<redacted>")
        tail = text.splitlines()[-lines:]
        parts.append(f"--- {path.name} (last {len(tail)} lines) ---\n" + "\n".join(tail))
    return "\n".join(parts)


def _assert_port_released(port: int) -> None:
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        probe.bind(("127.0.0.1", port))
    finally:
        probe.close()


def main() -> None:
    root = Path(sys.argv[1]).absolute()
    executable_dir = Path(sys.argv[2]).absolute()
    forced = sys.argv[3] if len(sys.argv) > 3 else None  # the resnapshot answer to provoke
    # Armed here, not by the caller: entering the user namespace clears a parent-death signal.
    bh_run._die_with_parent()
    subprocess.run(["ip", "link", "set", "lo", "up"], check=True)

    home = root / "home"
    workspace = root / "workspace"
    credentials = root / "credentials"
    logs = root / "logs"
    for path in (home, workspace, credentials, logs):
        path.mkdir(mode=0o700, parents=True)
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("BEADS_")
        and key
        not in {
            "BEADHIVE_FRAME_BRIDGE_CALL_DEADLINE_SECONDS",
            "BEADHIVE_FRAME_BRIDGE_DAEMON_CREDENTIAL_FILE",
            "BEADHIVE_FRAME_BRIDGE_JWKS_FILE",
            "BEADHIVE_FRAME_BRIDGE_SUBJECTS_FILE",
            "CREDENTIALS_DIRECTORY",
            "NOTIFY_SOCKET",
        }
    }
    env.update(
        {
            "BH_HOME": str(home),
            "GIT_WORKSPACE": str(workspace),
            "OTEL_SDK_DISABLED": "true",
            "NO_COLOR": "1",
        }
    )
    os.environ["BH_HOME"] = str(home)
    host.mint_if_needed()
    hive = _seed_hive(workspace, env)
    verifier = (home / "daemon-credentials.json").absolute()
    provisioned = daemon_auth.provision_credential_file(
        verifier,
        credential_id="frame-bridge",
        audience="beadhive-host",
        principal="service:frame-bridge",
        scopes=(AuthScope.OPERATOR_READ,),
        expires_at=int(time.time()) + 3_600,
    )
    bearer = provisioned.bearer.reveal_for_authority()
    bearer_file = (credentials / "daemon-bearer").absolute()
    bearer_file.write_text(f"{bearer}\n", encoding="ascii")
    bearer_file.chmod(0o600)
    _write_daemon_config(home, verifier)
    caller_token = _new_caller_credentials(credentials)
    fail_next_export = _export_fault(root / "export-fault", env) if forced else None

    def diagnose() -> str:
        return _log_tails(logs, (bearer, caller_token))

    daemon: subprocess.Popen[bytes] | None = None
    bridge: subprocess.Popen[bytes] | None = None
    daemon_output: threading.Thread | None = None
    handles: list[BinaryIO] = []
    child_pids: list[int] = []
    observed_payloads: list[str] = []
    coverage: set[str] = set()

    def open_log(name: str) -> BinaryIO:
        handles.append((logs / name).open("wb", buffering=0))
        return handles[-1]

    def start_bridge(log_name: str) -> _BridgeStart:
        nonlocal bridge
        start = _BridgeStart(
            executable_dir / "beadhive-frame-bridge",
            cwd=hive,
            env={
                **env,
                "CREDENTIALS_DIRECTORY": str(credentials),
                "BEADHIVE_FRAME_BRIDGE_SOURCE_MODE": "live",
            },
            log=open_log(log_name),
        )
        bridge = start.process
        child_pids.append(bridge.pid)
        return start

    try:
        daemon_log = open_log("daemon.log")
        daemon = _start(executable_dir / "bh-host-daemon", cwd=hive, env=env, out=subprocess.PIPE)
        child_pids.append(daemon.pid)
        daemon_output = _await_daemon_listening(daemon, daemon_log)
        health = httpx.get(f"{DAEMON_ORIGIN}/health", timeout=None, trust_env=False)
        assert health.status_code == 200
        assert health.json()["ready"] is True

        start_bridge("bridge.log").await_ready()
        bridge_health = httpx.get(
            f"{BRIDGE_ORIGIN}/healthz",
            headers={"Host": GATEWAY_HOST},
            timeout=None,
            trust_env=False,
        )
        assert bridge_health.json() == {"live": True, "contractVersion": "gateway.v1"}
        observed_payloads.append(bridge_health.text)
        coverage.add("health")

        caller_headers = {
            "Authorization": f"Bearer {caller_token}",
            "Origin": APP_ORIGIN,
            "Host": GATEWAY_HOST,
        }
        with httpx.Client(base_url=BRIDGE_ORIGIN, timeout=None, trust_env=False) as client:
            discovery = client.get("/v1/instances", params={"limit": "50"}, headers=caller_headers)
            assert discovery.status_code == 200, discovery.text
            assert discovery.json()["items"][0]["availability"] == "online"
            coverage.add("authenticated discovery")
            snapshot = client.get("/v1/instances/dev/demo/snapshot", headers=caller_headers)
            assert snapshot.status_code == 200, snapshot.text
            snapshot_body = snapshot.json()
            revision = snapshot_body["snapshot"]["revision"]
            cursor = snapshot_body["snapshot"]["eventCursor"]
            assert snapshot_body["contractVersion"] == "gateway.v1"
            assert snapshot_body["snapshot"]["workItems"]
            refresh = client.post(
                "/v1/instances/dev/demo/commands/refresh",
                headers={**caller_headers, "Content-Type": "application/json"},
                json={
                    "schemaVersion": 1,
                    "correlationId": "123e4567-e89b-42d3-a456-426614174000",
                    "expectedRevision": revision,
                },
            )
            assert refresh.status_code == 200, refresh.text
            assert refresh.json()["result"] == {"status": "completed", "revision": revision}
            stale_refresh = client.post(
                "/v1/instances/dev/demo/commands/refresh",
                headers={**caller_headers, "Content-Type": "application/json"},
                json={
                    "schemaVersion": 1,
                    "correlationId": "223e4567-e89b-42d3-a456-426614174000",
                    "expectedRevision": "sha256:" + "f" * 64,
                },
            )
            assert stale_refresh.status_code == 409
            assert stale_refresh.json()["error"]["code"] == "scope_conflict"
            coverage.add("revision-checked refresh")
            first_cursor = _read_one_sse_event(
                client,
                cursor=cursor,
                headers=caller_headers,
                mutate=lambda _: _run(
                    "bd", "create", "Frame Bridge event one", "--type", "task", cwd=hive, env=env
                ),
                diagnose=diagnose,
            )

        # Reconnect across a bridge restart: the new process resumes the daemon's cursor exactly
        # as a client reconnecting after a restart, and the old process's exit is what frees the
        # subject's one stream slot. That one running bridge frees it on disconnect is proved by
        # test_frame_bridge_runtime.py, which can see the bridge finish with the first stream.
        assert bridge is not None
        _stop(bridge)
        start_bridge("bridge-reconnect.log").await_ready()
        with httpx.Client(base_url=BRIDGE_ORIGIN, timeout=None, trust_env=False) as client:

            def create(title: str) -> None:
                _run("bd", "create", title, "--type", "task", cwd=hive, env=env)

            def interrupt(lines: _EventLines) -> None:
                fail_next_export(lines, daemon=daemon, bridge=bridge)

            if forced == STALE_CURSOR:
                # Spend the epoch change on a stream of its own; the reconnect's cursor is then
                # stale before its stream opens.
                try:
                    _read_one_sse_event(
                        client,
                        cursor=first_cursor,
                        headers=caller_headers,
                        mutate=interrupt,
                        diagnose=diagnose,
                    )
                except _ResnapshotRequired as required:
                    assert required.answer == CONTROL_EVENT, required
                else:
                    raise AssertionError("a failed export did not start a new epoch")
            delivery, second_cursor = _reconnect(
                client,
                cursor=first_cursor,
                headers=caller_headers,
                create=create,
                diagnose=diagnose,
                interrupt=interrupt if forced == CONTROL_EVENT else None,
            )
            coverage.add(delivery)
            observed_payloads.extend(
                [
                    discovery.text,
                    snapshot.text,
                    refresh.text,
                    stale_refresh.text,
                    first_cursor,
                    second_cursor,
                ]
            )

        for process in (daemon, bridge):
            assert process is not None
            assert bearer.encode() not in Path(f"/proc/{process.pid}/cmdline").read_bytes()
            assert bearer.encode() not in Path(f"/proc/{process.pid}/environ").read_bytes()

        _stop(bridge)
        bearer_file.write_text("bh1.wrong." + "w" * 43, encoding="ascii")
        bearer_file.chmod(0o600)
        start_bridge("bridge-wrong.log").await_ready()
        wrong_snapshot = httpx.get(
            f"{BRIDGE_ORIGIN}/v1/instances/dev/demo/snapshot",
            headers=caller_headers,
            timeout=None,
            trust_env=False,
        )
        assert wrong_snapshot.status_code == 503
        assert wrong_snapshot.json()["error"]["code"] == "runtime_unavailable"
        observed_payloads.append(wrong_snapshot.text)
        _stop(bridge)

        bearer_file.write_text("malformed", encoding="ascii")
        bearer_file.chmod(0o600)
        start_bridge("bridge-malformed.log").await_refusal()
        bearer_file.unlink()
        start_bridge("bridge-missing.log").await_refusal()
        coverage.add("credential failure")
        _stop(daemon)
    except BaseException:
        print(diagnose(), file=sys.stderr, flush=True)
        raise
    finally:
        _discard(bridge)
        _discard(daemon)
        if daemon_output is not None:
            daemon_output.join()
        for handle in handles:
            handle.close()

    assert bearer not in snapshot.text
    coverage.add("redacted snapshot")
    assert bearer not in "".join(observed_payloads)
    for log_path in logs.iterdir():
        assert bearer.encode() not in log_path.read_bytes()
    for path in root.rglob("*"):
        if path.is_file() and path != bearer_file:
            assert bearer.encode() not in path.read_bytes()
    coverage.add("secret redaction")
    assert not [path for path in root.rglob("*.sock")]
    assert not [pid for pid in child_pids if Path(f"/proc/{pid}").exists()]
    _assert_port_released(8420)
    _assert_port_released(8787)
    shutil.rmtree(root)
    assert not root.exists()
    coverage.add("process/socket/credential/temp-state cleanup")
    print(
        json.dumps(
            {
                "status": "ok",
                "contractVersion": "gateway.v1",
                "coverage": sorted(coverage),
            }
        )
    )


if __name__ == "__main__":
    main()
