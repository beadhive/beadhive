"""bh-i6ggn: the conformance cache and the installable in-tree heartbeat sender units."""

from __future__ import annotations

import ast
import functools
import json
import plistlib
import re
from pathlib import Path

import httpx
import pytest

from beadhive import heartbeat_conformance as hc
from beadhive import heartbeat_diagnostics, heartbeat_report, hq_service_adapter
from beadhive import heartbeat_sender as sender
from beadhive.hq_framelease_contracts import HeartbeatError
from beadhive.hq_port import FrameAnchor, HqRefused, HqRouteError, HqUnavailable

ENV = {"BH_HOME": "/home/frame/.beadhive", "PATH": "/opt/bh/bin:/usr/bin"}
PY = "/opt/bh/venv/bin/python"


@pytest.fixture
def cache(monkeypatch, tmp_path):
    path = tmp_path / "heartbeat" / "conformance.json"
    from beadhive import heartbeat_report

    monkeypatch.setattr(heartbeat_report, "conformance_cache_path", lambda: path)
    return path


def _passing():
    return [{"id": name, "status": "pass"} for name in hc.CACHED_CHECK_IDS]


def test_refresh_writes_measured_at_and_reads_back(cache):
    cached = hc.refresh(_passing, path=cache, clock=iter([100.0, 330.0]).__next__)
    assert cached == hc.read(cache)
    assert cached.measured_at == 100.0 and cached.duration_seconds == 230.0
    document = json.loads(cache.read_text())
    assert document["format"] == hc.CACHE_FORMAT
    assert document["measured_at"] == hc.stamp(100.0)
    assert not list(cache.parent.glob(".conformance-*")), "atomic write leaves no temp file"


def test_refresh_forces_unknown_or_missing_checks_to_fail(cache):
    cached = hc.refresh(lambda: [{"id": "hives-ready", "status": "pass"}], path=cache)
    assert dict(cached.checks) == {"host-config-partition": "fail", "hives-ready": "pass"}


@pytest.mark.parametrize(
    "content",
    [
        "not json",
        json.dumps({"format": "other"}),
        json.dumps({"format": hc.CACHE_FORMAT, "measured_at": "2026-10-06T00:00:00", "checks": []}),
        json.dumps(
            {
                "format": hc.CACHE_FORMAT,
                "measured_at": "2026-10-06T00:00:00+00:00",
                "checks": [{"id": "hives-ready", "status": "pass"}],
            }
        ),
    ],
    ids=["garbage", "format", "naive-time", "check-set"],
)
def test_malformed_cache_reads_as_absent(cache, content):
    cache.parent.mkdir(parents=True)
    cache.write_text(content)
    assert hc.read(cache) is None


def test_overlapping_conformance_runs_skip_instead_of_stacking(cache):
    inner = []

    def measure():
        inner.append(hc.refresh(lambda: pytest.fail("second run must not measure"), path=cache))
        return _passing()

    assert hc.refresh(measure, path=cache) is not None
    assert inner == [None]


def test_beat_checks_bound_and_future_skew():
    cached = hc.CachedConformance(1000.0, 1.0, tuple((n, "pass") for n in hc.CACHED_CHECK_IDS))
    age = hc.AGE_CHECK_ID
    assert hc.beat_checks(cached, now=1000.0 + hc.CONFORMANCE_MAX_AGE_SECONDS)[age]["status"] == (
        "pass"
    )
    assert hc.beat_checks(cached, now=1001.0 + hc.CONFORMANCE_MAX_AGE_SECONDS)[age]["status"] == (
        "fail"
    )
    skewed = 1000.0 - hc.FUTURE_SKEW_SECONDS - 1
    assert hc.beat_checks(cached, now=skewed)[age]["status"] == "fail"


def test_status_reports_age_against_bound(cache):
    hc.refresh(_passing, path=cache, clock=lambda: 5000.0)
    fresh = sender.status(now=5060.0)
    assert fresh["fresh"] and fresh["age_seconds"] == 60.0
    assert fresh["bound_seconds"] == hc.CONFORMANCE_MAX_AGE_SECONDS
    assert not sender.status(now=5001.0 + hc.CONFORMANCE_MAX_AGE_SECONDS)["fresh"]


# --- units: one TTL source, start/stop/verify documented ----------------------------------


def _ini(content: bytes) -> dict[str, str]:
    return dict(re.findall(r"^(\w+)=(.*)$", content.decode(), re.M))


def test_systemd_units_derive_timing_from_the_in_tree_constants():
    units = {unit.name: unit.content for unit in sender.systemd_units(PY, ENV)}
    assert set(units) == {
        "beadhive-heartbeat.service",
        "beadhive-heartbeat.timer",
        "beadhive-heartbeat-conformance.service",
        "beadhive-heartbeat-conformance.timer",
        "beadhive-session-renew.service",
        "beadhive-session-renew.timer",
    }
    beat, beat_timer = (
        _ini(units["beadhive-heartbeat.service"]),
        _ini(units["beadhive-heartbeat.timer"]),
    )
    conf = _ini(units["beadhive-heartbeat-conformance.service"])
    conf_timer = _ini(units["beadhive-heartbeat-conformance.timer"])
    assert int(beat_timer["OnUnitActiveSec"]) == hc.INTERVAL_SECONDS
    assert int(conf_timer["OnUnitActiveSec"]) == hc.CONFORMANCE_INTERVAL_SECONDS
    # A beat must finish (or be killed) well before the lease it renews can lapse.
    assert int(beat["TimeoutStartSec"]) < hc.LEASE_DURATION_SECONDS
    assert int(conf["TimeoutStartSec"]) == hc.CONFORMANCE_MAX_AGE_SECONDS
    assert beat["ExecStart"] == f'"{PY}" "-m" "beadhive.heartbeat_sender" "beat"'
    # The session renewal (bh-owqdg) has its own timer, independent of conformance.
    renew = _ini(units["beadhive-session-renew.service"])
    renew_timer = _ini(units["beadhive-session-renew.timer"])
    assert int(renew_timer["OnUnitActiveSec"]) == hc.RENEW_INTERVAL_SECONDS
    assert int(renew["TimeoutStartSec"]) <= hc.RENEW_INTERVAL_SECONDS
    assert renew["ExecStart"] == f'"{PY}" "-m" "beadhive.heartbeat_sender" "renew"'
    assert conf["ExecStart"].endswith('"conformance"')
    assert (
        'Environment="BH_HOME=/home/frame/.beadhive"'
        in units["beadhive-heartbeat.service"].decode()
    )


def test_launchd_units_derive_timing_from_the_in_tree_constants():
    units = {unit.name: plistlib.loads(unit.content) for unit in sender.launchd_units(PY, ENV)}
    beat = units["dev.beadhive.heartbeat.plist"]
    conf = units["dev.beadhive.heartbeat-conformance.plist"]
    assert beat["StartInterval"] == hc.INTERVAL_SECONDS
    assert conf["StartInterval"] == hc.CONFORMANCE_INTERVAL_SECONDS
    assert beat["ProgramArguments"] == [PY, "-m", "beadhive.heartbeat_sender", "beat"]
    assert conf["EnvironmentVariables"] == ENV
    renew = units["dev.beadhive.session-renew.plist"]
    assert renew["StartInterval"] == hc.RENEW_INTERVAL_SECONDS
    assert renew["ProgramArguments"] == [PY, "-m", "beadhive.heartbeat_sender", "renew"]


@pytest.mark.reads_repo(
    paths=["src/beadhive/heartbeat_report.py", "src/beadhive/heartbeat_sender.py"]
)
def test_ttl_has_one_in_tree_source():
    """No sender module restates the TTL: only heartbeat_conformance names the number."""
    from pathlib import Path

    import beadhive

    root = Path(beadhive.__file__).parent
    for name in ("heartbeat_report.py", "heartbeat_sender.py"):
        text = (root / name).read_text()
        assert 'leaseDurationSeconds": 300' not in text
        assert not re.search(r"\b900\b", text), name
    assert hc.CONFORMANCE_MAX_AGE_SECONDS == hc.LEASE_DURATION_SECONDS


def test_units_install_and_remove(tmp_path, monkeypatch):
    monkeypatch.setattr(sender, "_environment", lambda: ENV)
    for platform, count in (("systemd", 6), ("launchd", 3)):
        directory = tmp_path / platform
        written = sender.install(platform, directory)
        assert len(written) == count and all(path.is_file() for path in written)
        assert sender.remove(platform, directory) == written
        assert not any(directory.iterdir())


def test_module_entrypoint_prints_units_and_status(cache, monkeypatch, capsys):
    monkeypatch.setattr(sender, "_environment", lambda: ENV)
    assert sender.main(["units", "--platform", "systemd"]) == 0
    assert "beadhive-heartbeat.timer" in capsys.readouterr().out
    assert sender.main(["status"]) == 1  # no cache yet: not fresh
    hc.refresh(_passing, path=cache)
    assert sender.main(["status"]) == 0


def test_beat_refusal_is_redacted(monkeypatch, capsys):
    def boom(_free):
        raise RuntimeError("password=SECRET")

    monkeypatch.setattr(sender, "_beat", boom)
    assert sender.main(["beat"]) == 1
    captured = capsys.readouterr()
    assert "SECRET" not in captured.out + captured.err


def test_docstring_documents_start_stop_and_verify():
    doc = sender.__doc__
    for needle in ("enable --now", "disable --now", "list-timers", "bootstrap", "bootout"):
        assert needle in doc
    assert "status" in doc


# --- bh-atdi0: HOME / WorkingDirectory and regenerating over installed units ---------------


@pytest.fixture
def installing(monkeypatch, tmp_path):
    """An installing environment: HOME, BH_HOME, PATH from the operator's shell, and the
    stable entry-point directory units run through."""
    from beadhive import heartbeat_report

    home = tmp_path / "operator-home"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PATH", "/opt/bh/bin:/usr/bin")
    monkeypatch.setenv("BH_UNIT_BIN_DIR", "/opt/stable/bin")
    monkeypatch.delenv("BH_UNIT_PATH_EXTRA", raising=False)
    monkeypatch.delenv("GIT_WORKSPACE", raising=False)
    monkeypatch.setattr(heartbeat_report, "bh_home", lambda: home / ".beadhive")
    return home


def test_launchd_units_carry_home_bh_home_and_working_directory(installing):
    for unit in sender.launchd_units(PY):
        payload = plistlib.loads(unit.content)
        assert payload["EnvironmentVariables"] == {
            "HOME": str(installing),
            "BH_HOME": str(installing / ".beadhive"),
            # Generated, never the installing shell's PATH (bh-nopyf).
            "PATH": sender.service_launcher.unit_path("/opt/stable/bin"),
        }
        assert payload["WorkingDirectory"] == str(installing)
    custom = sender.launchd_units(PY, working_directory="/srv/frame")
    assert plistlib.loads(custom[0].content)["WorkingDirectory"] == "/srv/frame"


def test_systemd_units_carry_home_bh_home_and_working_directory(installing):
    for unit in sender.systemd_units(PY):
        if not unit.name.endswith(".service"):
            continue
        text = unit.content.decode()
        assert f'Environment="HOME={installing}"' in text
        assert f'Environment="BH_HOME={installing / ".beadhive"}"' in text
        assert _ini(unit.content)["WorkingDirectory"] == str(installing)


def test_reinstall_keeps_operator_set_launchd_values(installing, tmp_path):
    directory = tmp_path / "agents"
    sender.install("launchd", directory)
    path = directory / "dev.beadhive.heartbeat.plist"
    payload = plistlib.loads(path.read_bytes())
    payload["EnvironmentVariables"]["HOME"] = "/Users/operator"
    payload["EnvironmentVariables"]["FNOX_PROFILE"] = "frame"
    payload["WorkingDirectory"] = "/Users/operator/work"
    payload["Nice"] = 5
    payload["ProgramArguments"] = ["/old/python", "-m", "beadhive.heartbeat_sender", "beat"]
    path.write_bytes(plistlib.dumps(payload))
    kept: list[str] = []
    sender.install("launchd", directory, kept=kept)
    merged = plistlib.loads(path.read_bytes())
    assert merged["EnvironmentVariables"]["HOME"] == "/Users/operator"
    assert merged["EnvironmentVariables"]["FNOX_PROFILE"] == "frame"
    assert merged["WorkingDirectory"] == "/Users/operator/work"
    assert merged["Nice"] == 5
    # What bh generates is regenerated: the installed interpreter, never the stale one.
    assert merged["ProgramArguments"][0] != "/old/python"
    assert sorted(kept) == sorted(
        f"dev.beadhive.heartbeat.plist: {name}"
        for name in ("HOME", "FNOX_PROFILE", "WorkingDirectory", "Nice")
    )
    # Untouched units are regenerated byte-identically, keeping nothing.
    other = directory / "dev.beadhive.heartbeat-conformance.plist"
    assert plistlib.loads(other.read_bytes())["WorkingDirectory"] == str(installing)
    # --replace is the explicit way to drop them.
    sender.install("launchd", directory, replace=True)
    assert "FNOX_PROFILE" not in plistlib.loads(path.read_bytes())["EnvironmentVariables"]


def test_reinstall_keeps_systemd_environment_and_refuses_to_drop_other_directives(
    installing, tmp_path, capsys
):
    directory = tmp_path / "user"
    sender.install("systemd", directory)
    path = directory / "beadhive-heartbeat.service"
    text = path.read_text().replace(
        "Nice=0\n",
        "Nice=0\nEnvironment=HOME=/home/operator FNOX_PROFILE=frame\n"
        "WorkingDirectory=/home/operator\n",
    )
    path.write_text(text)
    kept: list[str] = []
    sender.install("systemd", directory, kept=kept)
    merged = path.read_text()
    assert 'Environment="HOME=/home/operator"' in merged
    assert 'Environment="FNOX_PROFILE=frame"' in merged
    assert _ini(merged.encode())["WorkingDirectory"] == "/home/operator"
    assert merged.count("WorkingDirectory=") == 1
    assert {item.split(": ")[1] for item in kept} == {"HOME", "FNOX_PROFILE", "WorkingDirectory"}

    path.write_text(merged.replace("Nice=0\n", "Nice=0\nMemoryMax=1G\n"))
    before = {item: item.read_bytes() for item in directory.iterdir()}
    with pytest.raises(sender.service_units.UnitConflict) as refused:
        sender.install("systemd", directory)
    assert "-MemoryMax=1G" in refused.value.diff
    assert {item: item.read_bytes() for item in directory.iterdir()} == before
    args = ["units", "--platform", "systemd", "--install", "--dir", str(directory)]
    assert sender.main(args) == 1
    err = capsys.readouterr().err
    assert "-MemoryMax=1G" in err and "--replace" in err
    assert sender.main([*args, "--replace"]) == 0
    assert "MemoryMax" not in path.read_text()


# ---- session refusal diagnostics (bh-y65wd) -----------------------------------------------

SECRET = "SECRET-tok3n"
LOCAL_CAUSE = (
    "installed release differs from reviewed grant; operator upgrade required "
    "(see docs/design/frame-release-upgrade-runbook.md, Active frame release rotation)"
)
SESSION_VERBS = {"conformance": "session evidence", "renew": "session renewal"}
ANCHOR = FrameAnchor(
    principal="frame_principal_a", frame="frame-a", epoch=3, holder="host-a", instance="inst-a"
)


@pytest.fixture
def session_host(monkeypatch, tmp_path):
    """An ``hq.route: api`` sender whose two session verbs reach the real port renewer. The
    returned callable installs an hq-service adapter over a mock transport."""
    monkeypatch.setenv("BH_HOME", str(tmp_path / "bh-home"))
    host_file = tmp_path / "config.yaml"
    host_file.write_text("{}\n")
    monkeypatch.setenv("BH_CONFIG", str(host_file))
    monkeypatch.setenv("BH_HQ_ROUTE", "api")
    monkeypatch.setattr(heartbeat_report, "refresh_conformance", lambda: object())
    monkeypatch.setattr(heartbeat_report, "_ACCEPTED", {})
    monkeypatch.setattr(sender, "status", lambda: {"fresh": True})

    def install(handler, *, beat_source=None):
        adapter = hq_service_adapter.HqServiceAdapter(
            httpx.Client(transport=httpx.MockTransport(handler), base_url="http://hq"),
            verifier=lambda _method, payload: payload,
            signing_key=str(tmp_path / "never-read"),
            frame=ANCHOR.frame,
        )
        adapter._beat_source = beat_source or functools.partial(
            hq_service_adapter._frame_beat_source, port=adapter
        )
        adapter.read_frame_anchor = lambda **_kwargs: ANCHOR
        monkeypatch.setattr(sender, "_select_port", lambda: adapter)
        return adapter

    return install


def _unreached(request):
    pytest.fail(f"no request may be sent: {request.url}")


def _run(verb, capsys) -> str:
    """All of stderr (log lines too) of the failing *verb*, which holds one refusal line."""
    assert sender.main([verb]) == 1
    captured = capsys.readouterr()
    prefix = f"{SESSION_VERBS[verb]} refused: "
    (line,) = [text for text in captured.err.splitlines() if text.startswith(prefix)]
    assert line.endswith("; verify grant, configuration and runtime")
    return captured.out + captured.err


@pytest.mark.parametrize("verb", SESSION_VERBS)
def test_local_heartbeat_error_behind_the_beat_source_is_printed(
    verb, session_host, monkeypatch, capsys
):
    def refuse(*_args, **_kwargs):
        raise HeartbeatError(LOCAL_CAUSE)

    monkeypatch.setattr(heartbeat_report, "generate", refuse)
    session_host(_unreached)
    assert (
        "HqUnavailable: renew_session: no beat available (release); "
        f"caused by HeartbeatError: {LOCAL_CAUSE};"
    ) in _run(verb, capsys)


def _envelope(status, code, *, retryable=False):
    body = {
        "error": {
            "code": code,
            "message": f"token={SECRET}",
            "retryable": retryable,
            "requestId": SECRET,
            "details": {"reason": f"Authorization: Bearer {SECRET}"},
        }
    }
    return lambda _request: httpx.Response(status, json=body)


@pytest.mark.parametrize("verb", SESSION_VERBS)
@pytest.mark.parametrize(
    ("status", "code", "retryable", "shown"),
    [
        (409, "epoch_stale", False, "HqRefused [hq-service refusal code=epoch_stale, HTTP 409]"),
        (
            503,
            "storage_unavailable",
            True,
            "HqUnavailable [hq-service refusal code=storage_unavailable, HTTP 503]: "
            "hq-service answered 503 (detail withheld)",
        ),
        # No definite mapping: the whole error object lands in the exception text.
        (
            422,
            "brand_new_code",
            False,
            "HqUnavailable [hq-service refusal code=brand_new_code, HTTP 422]: "
            "hq-service answered 422 (detail withheld)",
        ),
    ],
)
def test_service_refusal_prints_its_code_and_never_the_body(
    verb, status, code, retryable, shown, session_host, monkeypatch, capsys
):
    """A refusal of the renew POST itself; signing is stubbed, so no key is needed."""
    from beadhive import hq_sql_signatures
    from beadhive.hq_framelease_contracts import HeartbeatLease

    corpus = Path(__file__).parent / "fixtures/hq_service_contract/session_v1"
    request = json.loads((corpus / "renew-accepted-first-beat.json").read_text())["request"]
    spec = json.loads(request["body"])["spec"]
    del spec["signature"]
    lease = HeartbeatLease.model_validate(spec).model_copy(
        update={
            "frame_id": ANCHOR.frame,
            "epoch": ANCHOR.epoch,
            "holderIdentity": ANCHOR.holder,
            "instance_ref": ANCHOR.instance,
        }
    )
    monkeypatch.setattr(hq_sql_signatures, "sign_heartbeat", lambda *_a, **_k: {"spec": {}})
    session_host(_envelope(status, code, retryable=retryable), beat_source=lambda _anchor: lease)
    err = _run(verb, capsys)
    assert shown in err
    assert SECRET not in err and "Bearer" not in err


@pytest.mark.parametrize("verb", SESSION_VERBS)
def test_service_refusal_of_the_grant_read_keeps_its_code(verb, session_host, capsys):
    """The refusal passes through both ``from None`` wrappers (generate, the beat source)."""
    session_host(_envelope(403, "caller_not_bound"))
    err = _run(verb, capsys)
    assert "HqUnavailable: renew_session: no beat available (grant)" in err
    assert "caused by HqRefused [hq-service refusal code=caller_not_bound, HTTP 403]" in err
    assert SECRET not in err and "Bearer" not in err


def _chained():
    try:
        try:
            raise OSError(2, "No such file", f"/home/frame/{SECRET}/id_ed25519")
        except OSError as cause:
            raise HqUnavailable(f"hq-service unreachable: {SECRET}") from cause
    except HqUnavailable as exc:
        return exc


def _implicit_context():
    try:
        try:
            raise KeyError(SECRET)
        except KeyError:
            raise RuntimeError(f"connect mysql://frame:{SECRET}@hq/db failed")  # noqa: B904
    except RuntimeError as exc:
        return exc


def _tagged(code):
    error = HqRefused(code, SECRET)
    error.service_code, error.service_status = code, 409
    return error


SECRET_BEARING = {
    "arbitrary": lambda: RuntimeError(f"password={SECRET}"),
    "os-path": lambda: FileNotFoundError(2, "No such file", f"/run/creds/{SECRET}"),
    "git-output": lambda: HeartbeatError(f"fatal: https://x:{SECRET}@host/hq.git denied"),
    "extended-safe-text": lambda: HeartbeatError(f"{LOCAL_CAUSE} key={SECRET}"),
    "response-body": lambda: HqUnavailable(
        f"hq-service returned an unusable renew result: {{'token': '{SECRET}'}}"
    ),
    "gateway-reason": lambda: HqUnavailable(f"hq-service answered 403: {SECRET}"),
    "invalid-lease": lambda: HqRefused(
        "beat_schema_invalid", f"beat source built an invalid lease: {SECRET}"
    ),
    "route-value": lambda: HqRouteError(f"hq.route must be one of sql, api, not '{SECRET}'"),
    "release-shape": lambda: HeartbeatError(
        f"installed release {SECRET} is outside the granted release policy x or not an active "
        "catalogued release; operator upgrade required"
    ),
    "hostile-code": lambda: _tagged(f"token={SECRET}"),
    "cause-chain": _chained,
    "implicit-context": _implicit_context,
}


@pytest.mark.parametrize("verb", SESSION_VERBS)
@pytest.mark.parametrize("case", SECRET_BEARING)
def test_secret_bearing_exception_never_reaches_the_output(
    verb, case, session_host, monkeypatch, capsys
):
    error = SECRET_BEARING[case]()

    def boom(**_kwargs):
        raise error

    monkeypatch.setattr(heartbeat_report, "session_renewer", boom)
    monkeypatch.setattr(heartbeat_report, "publish_session_evidence", boom)
    err = _run(verb, capsys)
    assert type(error).__name__ in err
    assert SECRET not in err and "tok3n" not in err


def test_renew_loop_failure_prints_the_same_safe_description(monkeypatch, capsys):
    class OneTick:
        def run(self, *, on_error, **_kwargs):
            on_error(HeartbeatError(LOCAL_CAUSE))
            on_error(_tagged("grant_retired"))

    monkeypatch.setattr(heartbeat_report, "session_renewer", lambda **_kwargs: OneTick())
    assert sender.main(["renew", "--loop"]) == 0
    err = capsys.readouterr().err
    assert f"session renewal failed (HeartbeatError: {LOCAL_CAUSE}); retrying" in err
    assert "hq-service refusal code=grant_retired, HTTP 409" in err and SECRET not in err


@pytest.mark.reads_repo(paths=["src/beadhive/**"])
def test_fixed_session_refusal_messages_are_all_printable():
    """Drift guard: a new or reworded fixed message on these modules would be withheld."""
    names = {"HeartbeatError", "HqUnavailable", "HqRefused"}
    root = Path(heartbeat_diagnostics.__file__).parent
    checked = 0
    for module in (
        "heartbeat_report",
        "release_measurement",
        "hq_framelease_contracts",
        "hq_frame_grant",
    ):
        for node in ast.walk(ast.parse((root / f"{module}.py").read_text())):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)):
                continue
            if node.func.id not in names:
                continue
            for arg in node.args:
                if isinstance(arg, ast.Constant) and " " in str(arg.value):
                    assert heartbeat_diagnostics.safe_message(arg.value) == arg.value, module
                    checked += 1
    assert checked > 20


def test_release_range_refusal_is_printed_whole():
    message = (
        "installed release 0.41.0 is outside the granted release policy >=0.40,<0.41 or not "
        "an active catalogued release; operator upgrade required"
    )
    assert heartbeat_diagnostics.describe(HeartbeatError(message)) == f"HeartbeatError: {message}"


def test_refusal_with_no_reason_names_only_its_code():
    described = heartbeat_diagnostics.describe(HqRefused("runtime_refused"))
    assert described == "HqRefused [refusal code=runtime_refused]"
