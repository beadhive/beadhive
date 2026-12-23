"""Child-owned real-process proof for the authenticated Frame Bridge path."""

from __future__ import annotations

import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx
from cryptography.hazmat.primitives.asymmetric import rsa
from joserfc import jwt
from joserfc.jwk import RSAKey
from joserfc.jws import JWSRegistry

from beadhive import daemon_auth, host
from beadhive.daemon_contract import AuthScope

DAEMON_ORIGIN = "http://127.0.0.1:8420"
BRIDGE_ORIGIN = "http://127.0.0.1:8787"
GATEWAY_HOST = "gateway-dev.beadhive.cloud"
APP_ORIGIN = "https://app-dev.beadhive.cloud"
ISSUER = "https://rapid-snail-6758.clerk.accounts.dev"
AUDIENCE = "beadhive-gateway-dev"
SUBJECT = "user_dev_demo"
HIVE_ID = "github/beadhive/beadhive"
TIMEOUT = 20.0  # loopback HTTP round trips only; never bounds setup subprocesses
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


def _stop(process: subprocess.Popen[bytes] | None) -> None:
    if process is None or process.poll() is not None:
        return
    os.killpg(process.pid, signal.SIGTERM)
    try:
        process.wait(timeout=8)
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGKILL)
        process.wait(timeout=5)


def _wait_for_http(url: str, *, headers: dict[str, str] | None = None) -> httpx.Response:
    deadline = time.monotonic() + TIMEOUT
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        try:
            response = httpx.get(url, headers=headers, timeout=0.5, trust_env=False)
            if response.status_code < 500:
                return response
        except (httpx.HTTPError, OSError) as exc:
            last_error = exc
        time.sleep(0.05)
    raise RuntimeError("process did not expose its bounded health route") from last_error


def _wait_for_daemon_ready() -> httpx.Response:
    deadline = time.monotonic() + TIMEOUT
    while time.monotonic() < deadline:
        response = _wait_for_http(f"{DAEMON_ORIGIN}/health")
        if response.json().get("ready") is True:
            return response
        time.sleep(0.05)
    raise RuntimeError("host daemon did not become ready")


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
                "shutdown": {
                    "graceful_seconds": 3,
                    "request_drain_seconds": 2,
                    "telemetry_flush_seconds": 1,
                },
            }
        },
    }
    (home / "config.yaml").write_text(json.dumps(config), encoding="utf-8")


def _start(
    executable: Path,
    *,
    cwd: Path,
    env: dict[str, str],
    log_path: Path,
) -> tuple[subprocess.Popen[bytes], Any]:
    log = log_path.open("wb")
    process = subprocess.Popen(
        [str(executable)],
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=log,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    return process, log


class _ResnapshotRequired(AssertionError):
    """The bridge asked for a resnapshot: legal on a reconnect, a failure anywhere else."""

    def __init__(self, answer: str, problem: str) -> None:
        super().__init__(problem)
        self.answer = answer


@contextmanager
def _open_events(
    client: httpx.Client, *, cursor: str, headers: dict[str, str], diagnose: Callable[[], str]
) -> Iterator[Iterator[str]]:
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
        yield response.iter_lines()


def _next_invalidation(lines: Iterator[str], diagnose: Callable[[], str]) -> str:
    """The id of the stream's next event, which must be an invalidation.

    The bridge closes the stream after asking for a resnapshot (docs/FRAME_BRIDGE_V1.md, event
    replay). That close is read too: it is the signal that the subject's stream slot is free.
    """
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
    mutate: Callable[[], object],
    diagnose: Callable[[], str],
) -> str:
    """Open the stream, mutate, and return the first invalidation's id.

    The invalidation is awaited on the stream itself: the mutation runs only after the bridge
    has answered 200, which it does only once its daemon subscription is open, and nothing here
    waits on time. A failure reports what the stream carried and the processes' log tails,
    because the bridge's middleware turns an error inside the stream into a clean end.
    """
    with _open_events(client, cursor=cursor, headers=headers, diagnose=diagnose) as lines:
        mutate()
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
) -> tuple[str, str]:
    """Reconnect at *cursor*; return how delivery went on (a coverage name) and the last cursor.

    Normally the stream resumes: event two is the next sequence of the same epoch. When the daemon
    could not prove continuity (one failed ``bd export`` is enough) it starts a new epoch, and the
    bridge legally asks for a resnapshot, once. Then the protocol's own recovery is the proof: a
    snapshot of the new epoch that holds event two, and event three delivered from its cursor.
    """
    try:
        second = _read_one_sse_event(
            client,
            cursor=cursor,
            headers=headers,
            mutate=lambda: create("Frame Bridge event two"),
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


def _export_fault(directory: Path, env: dict[str, str]) -> Callable[[], None]:
    """Put a ``bd`` shim on *env*'s PATH; return a call that fails the daemon's next export.

    The call returns once that export has taken the fault. It waits on a FIFO only the shim writes,
    never on time; the daemon polls, and so exports, for as long as an event stream is open.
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

    def fail_next_export() -> None:
        with failed.open("r+b", buffering=0) as taken:  # r+: opening does not wait for the shim
            armed.touch()
            taken.read(1)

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
    subprocess.run(["ip", "link", "set", "lo", "up"], check=True, timeout=5)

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
            "BEADHIVE_FRAME_BRIDGE_DAEMON_CREDENTIAL_FILE",
            "BEADHIVE_FRAME_BRIDGE_JWKS_FILE",
            "BEADHIVE_FRAME_BRIDGE_SUBJECTS_FILE",
            "CREDENTIALS_DIRECTORY",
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
    handles: list[Any] = []
    child_pids: list[int] = []
    observed_payloads: list[str] = []
    coverage: set[str] = set()
    try:
        daemon, daemon_log = _start(
            executable_dir / "bh-host-daemon",
            cwd=hive,
            env=env,
            log_path=logs / "daemon.log",
        )
        child_pids.append(daemon.pid)
        handles.append(daemon_log)
        health = _wait_for_daemon_ready()
        assert health.status_code == 200

        bridge_env = {
            **env,
            "CREDENTIALS_DIRECTORY": str(credentials),
            "BEADHIVE_FRAME_BRIDGE_SOURCE_MODE": "live",
        }
        bridge, bridge_log = _start(
            executable_dir / "beadhive-frame-bridge",
            cwd=hive,
            env=bridge_env,
            log_path=logs / "bridge.log",
        )
        child_pids.append(bridge.pid)
        handles.append(bridge_log)
        bridge_health = _wait_for_http(f"{BRIDGE_ORIGIN}/healthz", headers={"Host": GATEWAY_HOST})
        assert bridge_health.json() == {"live": True, "contractVersion": "gateway.v1"}
        observed_payloads.append(bridge_health.text)
        coverage.add("health")

        caller_headers = {
            "Authorization": f"Bearer {caller_token}",
            "Origin": APP_ORIGIN,
            "Host": GATEWAY_HOST,
        }
        with httpx.Client(base_url=BRIDGE_ORIGIN, timeout=TIMEOUT, trust_env=False) as client:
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
                mutate=lambda: _run(
                    "bd", "create", "Frame Bridge event one", "--type", "task", cwd=hive, env=env
                ),
                diagnose=diagnose,
            )

        # Reconnect across a bridge restart. The bridge admits one stream per subject and frees
        # that slot only once it notices the disconnect, which Uvicorn reports asynchronously, so
        # reconnecting to the same process raced that notice (a fixed 0.2 s pause modelled it).
        # The old process's exit is the handshake instead: its slot dies with it, and the new
        # process resumes the daemon's cursor exactly as a client reconnecting after a restart.
        _stop(bridge)
        bridge, bridge_log = _start(
            executable_dir / "beadhive-frame-bridge",
            cwd=hive,
            env=bridge_env,
            log_path=logs / "bridge-reconnect.log",
        )
        child_pids.append(bridge.pid)
        handles.append(bridge_log)
        _wait_for_http(f"{BRIDGE_ORIGIN}/healthz", headers={"Host": GATEWAY_HOST})
        with httpx.Client(base_url=BRIDGE_ORIGIN, timeout=TIMEOUT, trust_env=False) as client:

            def create(title: str) -> None:
                if forced == CONTROL_EVENT and title == "Frame Bridge event two":
                    fail_next_export()
                _run("bd", "create", title, "--type", "task", cwd=hive, env=env)

            if forced == STALE_CURSOR:
                # Spend the epoch change on a stream of its own; the reconnect's cursor is then
                # stale before its stream opens.
                try:
                    _read_one_sse_event(
                        client,
                        cursor=first_cursor,
                        headers=caller_headers,
                        mutate=fail_next_export,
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
        bridge = None
        bearer_file.write_text("bh1.wrong." + "w" * 43, encoding="ascii")
        bearer_file.chmod(0o600)
        wrong, wrong_log = _start(
            executable_dir / "beadhive-frame-bridge",
            cwd=hive,
            env=bridge_env,
            log_path=logs / "bridge-wrong.log",
        )
        bridge = wrong
        child_pids.append(wrong.pid)
        handles.append(wrong_log)
        _wait_for_http(f"{BRIDGE_ORIGIN}/healthz", headers={"Host": GATEWAY_HOST})
        wrong_snapshot = httpx.get(
            f"{BRIDGE_ORIGIN}/v1/instances/dev/demo/snapshot",
            headers=caller_headers,
            timeout=TIMEOUT,
            trust_env=False,
        )
        assert wrong_snapshot.status_code == 503
        assert wrong_snapshot.json()["error"]["code"] == "runtime_unavailable"
        observed_payloads.append(wrong_snapshot.text)
        _stop(bridge)
        bridge = None

        bearer_file.write_text("malformed", encoding="ascii")
        bearer_file.chmod(0o600)
        malformed, malformed_log = _start(
            executable_dir / "beadhive-frame-bridge",
            cwd=hive,
            env=bridge_env,
            log_path=logs / "bridge-malformed.log",
        )
        bridge = malformed
        child_pids.append(malformed.pid)
        handles.append(malformed_log)
        assert malformed.wait(timeout=8) != 0
        bridge = None
        bearer_file.unlink()
        missing, missing_log = _start(
            executable_dir / "beadhive-frame-bridge",
            cwd=hive,
            env=bridge_env,
            log_path=logs / "bridge-missing.log",
        )
        bridge = missing
        child_pids.append(missing.pid)
        handles.append(missing_log)
        assert missing.wait(timeout=8) != 0
        bridge = None
        coverage.add("credential failure")
    finally:
        _stop(bridge)
        _stop(daemon)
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
