"""`bh host runtime stage <v>` (bh-vukgy5; host runtime ADR Decisions 1, 10 and 13).

No network, HQ, real uv or real `bh` runs here. The artifact is a small platform-tagged wheel
built in the test; the fake installer lays it out the way an installer does (purelib into
site-packages, `.data/scripts` into `bin/`, a RECORD), so the measured digest the stager
computes over the staged files can be checked against `measure_wheel` over the wheel's bytes,
the catalog's own measurement. No clock or sleep: the seal's time comes from an injected clock.
"""

from __future__ import annotations

import base64
import csv
import fcntl
import hashlib
import io
import json
import os
import subprocess
import zipfile
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

import httpx
import jsonschema
import pytest

from beadhive import host_runtime_stage as stage_mod
from beadhive.host_runtime_stage import CatalogAnswer, Seams, StageRefused, stage
from beadhive.hq_release_catalog import measure_wheel

pytestmark = pytest.mark.reads_repo(
    paths=[
        ".python-version",
        "crates/beadhive/src/payload.rs",
        "crates/beadhive/src/runtime/check.rs",
        "docs/schemas/host-runtime/release-seal-v1.schema.json",
        "src/beadhive/host_runtime_stage.py",
    ]
)

_REPO = Path(__file__).resolve().parents[1]
_SEAL_SCHEMA = json.loads(
    (_REPO / "docs/schemas/host-runtime/release-seal-v1.schema.json").read_text(encoding="utf-8")
)
_PLATFORM = "manylinux_2_34_x86_64"
_CLOCK = 1_796_412_600.0  # 2026-12-04T19:30:00Z


def make_wheel(
    out: Path, version: str, *, platform: str = _PLATFORM, body: str = "VALUE = 1\n"
) -> Path:
    """A minimal beadhive wheel: payload, wire stamp, dist-info and (platform) a `bh` script."""
    dist = f"beadhive-{version}.dist-info"
    files = {
        "beadhive/__init__.py": body.encode(),
        "beadhive/wire_release.json": json.dumps({"wire_release": "2.40.0"}).encode(),
        f"{dist}/METADATA": f"Metadata-Version: 2.1\nName: beadhive\nVersion: {version}\n".encode(),
        f"{dist}/WHEEL": f"Wheel-Version: 1.0\nTag: py3-none-{platform}\n".encode(),
    }
    if platform != "any":
        files[f"beadhive-{version}.data/scripts/bh"] = b"#!/bin/sh\nexit 0\n"
    rows = io.StringIO()
    writer = csv.writer(rows)
    for name, data in files.items():
        digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()
        writer.writerow([name, f"sha256={digest}", len(data)])
    writer.writerow([f"{dist}/RECORD", "", ""])
    files[f"{dist}/RECORD"] = rows.getvalue().encode()
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"beadhive-{version}-py3-none-{platform}.whl"
    with zipfile.ZipFile(path, "w") as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return path


class FakeInstaller:
    """Lays a wheel out like uv would; records each call."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, Any, ...]] = []

    def venv(self, env: Path, python: str) -> None:
        self.calls.append(("venv", env, python))
        (env / "bin").mkdir(parents=True)
        (env / "bin" / "python").write_text("#!/bin/sh\n", encoding="utf-8")
        (env / "lib" / "python3.12" / "site-packages").mkdir(parents=True)
        (env / "pyvenv.cfg").write_text("home = /usr\n", encoding="utf-8")

    def install(self, env: Path, requirement: str) -> None:
        self.calls.append(("install", env, requirement))
        assert (env / ".inuse").exists(), ".inuse is created before the install"
        wheel = Path(unquote(urlparse(requirement.split(" @ ", 1)[1]).path))
        site = env / "lib" / "python3.12" / "site-packages"
        record: list[list[str]] = []
        with zipfile.ZipFile(wheel) as archive:
            for info in archive.infolist():
                name = info.filename
                if name.endswith("/RECORD"):
                    continue
                if ".data/scripts/" in name:
                    dest = env / "bin" / Path(name).name
                    rel = os.path.relpath(dest, site)
                else:
                    dest, rel = site / name, name
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(archive.read(info))
                record.append([rel, "", ""])
        dist = next(site.glob("beadhive-*.dist-info"))
        rows = io.StringIO()
        csv.writer(rows).writerows([*record, [f"{dist.name}/RECORD", "", ""]])
        (dist / "RECORD").write_text(rows.getvalue(), encoding="utf-8")


class Fx:
    def __init__(self, tmp: Path) -> None:
        self.home = tmp / "home"
        self.home.mkdir()
        self.wheels = tmp / "wheels"
        self.installer = FakeInstaller()
        self.checked: list[Path] = []
        self.check_code: int | None = 0
        self.free = 10**12
        self.answer = CatalogAnswer(None)
        self.wheel: Path | None = None
        self.warnings: list[str] = []
        self.contract_since: str | None = None
        self.frame = False

    def fetch(self, version: str, dest: Path) -> Path:
        assert self.wheel is not None
        copy = dest / self.wheel.name
        copy.write_bytes(self.wheel.read_bytes())
        return copy

    def config_check(self, directory: Path) -> int | None:
        self.checked.append(directory)
        return self.check_code

    def seams(self) -> Seams:
        return Seams(
            catalog=lambda version: self.answer,
            fetch=self.fetch,
            installer=self.installer,
            config_check=self.config_check,
            disk_free=lambda path: self.free,
            clock=lambda: _CLOCK,
            contract_since=self.contract_since,
            frame=lambda: self.frame,
        )

    def stage(self, version: str, **kwargs):
        return stage(self.home, version, self.seams(), warn=self.warnings.append, **kwargs)

    def catalogued(self, wheel: Path) -> CatalogAnswer:
        measured = measure_wheel(wheel.read_bytes()).digest
        row = {
            "catalog": "beadhive",
            "version": "1.0.0",
            "measured_digest": measured,
            "status": "active",
        }
        return CatalogAnswer(row, measured, {})

    def seal(self, version: str) -> dict[str, Any]:
        return json.loads((self.home / "releases" / version / ".bh-release").read_text())


@pytest.fixture
def fx(tmp_path: Path) -> Fx:
    return Fx(tmp_path)


def test_a_release_is_built_in_place_verified_and_sealed_last(fx: Fx) -> None:
    fx.wheel = make_wheel(fx.wheels, "1.0.0")
    fx.answer = fx.catalogued(fx.wheel)

    result = fx.stage("1.0.0")

    directory = fx.home / "releases" / "1.0.0"
    assert result.outcome == "staged"
    seal = fx.seal("1.0.0")
    jsonschema.Draft202012Validator(_SEAL_SCHEMA).validate(seal)
    assert seal["version"] == "1.0.0"
    assert seal["wire_release"] == "2.40.0"
    assert "sha256:" + seal["measured_digest"] == fx.answer.measured_digest
    assert seal["artifact_sha256"] == hashlib.sha256(fx.wheel.read_bytes()).hexdigest()
    assert seal["target"] == "x86_64-unknown-linux-gnu"
    assert seal["artifact_verified"] is False
    assert seal["catalog_row"] == dict(fx.answer.row)
    assert seal["sealed_at"] == "2026-12-04T19:30:00Z"
    assert (directory / ".inuse").exists()
    assert (directory / "bin" / "bh").exists()
    assert not (fx.home / "releases" / "1.0.0.installing").exists()
    assert (fx.home / "releases" / "1.0.0.lock").exists()  # never deleted
    assert fx.checked == [directory]
    venv, install = fx.installer.calls
    assert venv == ("venv", directory, "3.12")
    assert install[2].startswith("beadhive @ file://")
    assert not list((fx.home / "releases").glob(".1.0.0.fetch.*")), "the download is removed"
    assert any("artifact_verified false" in w for w in fx.warnings)


def test_a_host_with_no_catalog_seals_a_null_catalog_row(fx: Fx) -> None:
    fx.wheel = make_wheel(fx.wheels, "1.0.0")
    fx.stage("1.0.0")
    assert fx.seal("1.0.0")["catalog_row"] is None
    assert any("no release catalog" in w for w in fx.warnings)


def test_extras_are_carried_from_the_current_seal(fx: Fx) -> None:
    fx.wheel = make_wheel(fx.wheels, "1.0.0")
    fx.stage("1.0.0", extras=["otel"])
    os.symlink("releases/1.0.0", fx.home / "current")
    fx.wheel = make_wheel(fx.wheels, "2.0.0")

    fx.stage("2.0.0", extras=["Release-Verify"])

    assert fx.seal("2.0.0")["extras"] == ["otel", "release-verify"]
    assert fx.installer.calls[-1][2].startswith("beadhive[otel,release-verify] @ file://")


def test_a_sealed_release_is_a_no_op(fx: Fx) -> None:
    fx.wheel = make_wheel(fx.wheels, "1.0.0")
    fx.stage("1.0.0")
    calls = len(fx.installer.calls)

    assert fx.stage("1.0.0").outcome == "already-staged"
    assert len(fx.installer.calls) == calls


def test_an_interrupted_build_starts_over(fx: Fx) -> None:
    leftover = fx.home / "releases" / "1.0.0"
    leftover.mkdir(parents=True)
    (leftover / "junk").write_text("half", encoding="utf-8")
    (fx.home / "releases" / "1.0.0.installing").touch()
    fx.wheel = make_wheel(fx.wheels, "1.0.0")

    assert fx.stage("1.0.0").outcome == "staged"
    assert not (leftover / "junk").exists()


@pytest.mark.parametrize("version", ["v1.0.0", "1.0.0 ", "01.0.0", "1.0.0-rc1", "", "..", "a/b"])
def test_an_invalid_version_is_refused(fx: Fx, version: str) -> None:
    with pytest.raises(StageRefused):
        fx.stage(version)
    assert fx.installer.calls == []


def test_low_disk_is_refused_before_anything_is_built(fx: Fx) -> None:
    fx.wheel = make_wheel(fx.wheels, "1.0.0")
    fx.stage("1.0.0")
    os.symlink("releases/1.0.0", fx.home / "current")
    size = stage_mod.tree_size(fx.home / "releases" / "1.0.0")
    fx.free = 2 * size - 1
    fx.wheel = make_wheel(fx.wheels, "2.0.0")

    with pytest.raises(StageRefused, match="twice the size of release 1.0.0"):
        fx.stage("2.0.0")
    assert not (fx.home / "releases" / "2.0.0").exists()
    assert not (fx.home / "releases" / "2.0.0.installing").exists()

    fx.free = 2 * size
    assert fx.stage("2.0.0").outcome == "staged"


def test_a_catalog_digest_mismatch_is_refused_and_nothing_is_sealed(fx: Fx) -> None:
    fx.wheel = make_wheel(fx.wheels, "1.0.0")
    fx.answer = CatalogAnswer(
        {"version": "1.0.0", "status": "active"}, None, {fx.wheel.name: "0" * 64}
    )

    with pytest.raises(StageRefused, match="catalog digest mismatch"):
        fx.stage("1.0.0")
    assert not (fx.home / "releases" / "1.0.0").exists()
    assert not (fx.home / "releases" / "1.0.0.installing").exists()


def test_a_matching_artifact_digest_passes(fx: Fx) -> None:
    fx.wheel = make_wheel(fx.wheels, "1.0.0")
    sha = hashlib.sha256(fx.wheel.read_bytes()).hexdigest()
    fx.answer = CatalogAnswer({"version": "1.0.0", "status": "active"}, None, {fx.wheel.name: sha})
    fx.stage("1.0.0")
    assert fx.seal("1.0.0")["artifact_verified"] is False  # the pure-wheel digest is not the row


def test_a_measured_digest_mismatch_is_refused_before_the_target_runs(fx: Fx) -> None:
    catalogued = make_wheel(fx.wheels / "real", "1.0.0")
    fx.answer = fx.catalogued(catalogued)
    fx.wheel = make_wheel(fx.wheels / "tampered", "1.0.0", body="VALUE = 2\n")

    with pytest.raises(StageRefused, match="measured-digest mismatch"):
        fx.stage("1.0.0")
    assert fx.checked == [], "the staged interpreter never ran"
    assert not (fx.home / "releases" / "1.0.0" / ".bh-release").exists()


def test_a_schema_refusal_from_a_contract_bearing_target_is_refused(fx: Fx) -> None:
    fx.wheel = make_wheel(fx.wheels, "1.0.0")
    fx.check_code = 1
    fx.contract_since = "1.0.0"

    with pytest.raises(StageRefused, match="refuses this host's config"):
        fx.stage("1.0.0")
    assert not (fx.home / "releases" / "1.0.0").exists(), "the built tree is removed"
    assert not (fx.home / "releases" / "1.0.0.installing").exists()


def test_exit_1_from_a_target_older_than_the_contract_is_inconclusive(fx: Fx) -> None:
    fx.wheel = make_wheel(fx.wheels, "1.0.0")
    fx.check_code = 1
    fx.contract_since = "1.0.1"

    assert fx.stage("1.0.0").outcome == "staged"
    assert any("older than the exit-code contract" in w for w in fx.warnings)


def test_while_the_contract_is_unset_exit_1_is_inconclusive(fx: Fx) -> None:
    fx.contract_since = None
    fx.wheel = make_wheel(fx.wheels, "1.0.0")
    fx.check_code = 1
    assert fx.stage("1.0.0").outcome == "staged"


def test_the_shipped_contract_starts_at_0_45_0() -> None:
    assert stage_mod.CONTRACT_SINCE == "0.45.0"
    assert stage_mod.Seams.__dataclass_fields__["contract_since"].default == "0.45.0"


def test_exit_1_from_a_contract_era_target_refuses_under_the_shipped_constant(fx: Fx) -> None:
    """A target at or after the real ``CONTRACT_SINCE`` that exits 1 is a schema refusal."""
    fx.contract_since = stage_mod.CONTRACT_SINCE
    fx.wheel = make_wheel(fx.wheels, "0.45.0")
    fx.check_code = 1

    with pytest.raises(StageRefused, match="refuses this host's config"):
        fx.stage("0.45.0")
    assert not (fx.home / "releases" / "0.45.0").exists(), "the built tree is removed"


def test_exit_1_from_a_pre_contract_target_stays_inconclusive_under_the_shipped_constant(
    fx: Fx,
) -> None:
    fx.contract_since = stage_mod.CONTRACT_SINCE
    fx.wheel = make_wheel(fx.wheels, "0.44.4")
    fx.check_code = 1

    assert fx.stage("0.44.4").outcome == "staged"
    assert any("older than the exit-code contract" in w for w in fx.warnings)


def test_the_contract_since_value_mirrors_the_rust_constant() -> None:
    check_rs = (_REPO / "crates/beadhive/src/runtime/check.rs").read_text(encoding="utf-8")
    want = "None" if stage_mod.CONTRACT_SINCE is None else f'Some("{stage_mod.CONTRACT_SINCE}")'
    assert f"pub const CONTRACT_SINCE: Option<&str> = {want};" in check_rs


@pytest.mark.parametrize(
    ("version", "since", "want"),
    [
        ("1.0.0", None, False),
        ("1.0.0", "1.0.0", True),
        ("0.9.9", "1.0.0", False),
        ("1.1.0rc1", "1.0.0", True),
        ("1.0.0rc1", "1.0.0", False),
    ],
)
def test_has_contract_is_the_rust_rule(version: str, since: str | None, want: bool) -> None:
    assert stage_mod.has_contract(version, since) is want


@pytest.mark.parametrize("code", [75, 70, 2, None])
def test_an_inconclusive_validate_stages_with_a_warning(fx: Fx, code: int | None) -> None:
    fx.wheel = make_wheel(fx.wheels, "1.0.0")
    fx.check_code = code

    assert fx.stage("1.0.0").outcome == "staged"
    assert any("inconclusive" in w for w in fx.warnings)


def test_a_pure_wheel_is_refused(fx: Fx) -> None:
    fx.wheel = make_wheel(fx.wheels, "1.0.0", platform="any")
    with pytest.raises(StageRefused, match="not a platform wheel"):
        fx.stage("1.0.0")


def test_a_wheel_of_another_version_is_refused(fx: Fx) -> None:
    fx.wheel = make_wheel(fx.wheels, "1.0.0")
    with pytest.raises(StageRefused, match="not 2.0.0"):
        fx.stage("2.0.0")


def test_a_held_install_lock_refuses_a_second_stage(fx: Fx) -> None:
    releases = fx.home / "releases"
    releases.mkdir()
    fd = os.open(releases / "1.0.0.lock", os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        with pytest.raises(StageRefused, match="holds 1.0.0.lock"):
            fx.stage("1.0.0")
    finally:
        os.close(fd)


def test_the_python_minor_is_the_repo_pin() -> None:
    assert (_REPO / ".python-version").read_text().strip() == stage_mod.PYTHON_MINOR
    payload_rs = (_REPO / "crates/beadhive/src/payload.rs").read_text(encoding="utf-8")
    assert f'pub const PYTHON_MINOR: &str = "{stage_mod.PYTHON_MINOR}";' in payload_rs


# ---------------------------------------------------------------- the real seams, faked out


def test_uv_builds_the_venv_and_installs_with_bytecode(tmp_path: Path) -> None:
    calls: list[tuple[list[str], dict[str, Any]]] = []

    def run(argv, **kwargs):
        calls.append((argv, kwargs))
        return subprocess.CompletedProcess(argv, 0)

    uv = stage_mod.UvInstaller(uv="uv", runner=run)
    uv.venv(tmp_path / "r", "3.12")
    uv.install(tmp_path / "r", "beadhive[otel] @ file:///w.whl")

    assert calls[0][0] == ["uv", "venv", "--python", "3.12", str(tmp_path / "r")]
    assert calls[1][0] == [
        "uv",
        "pip",
        "install",
        "--python",
        str(tmp_path / "r" / "bin" / "python"),
        "beadhive[otel] @ file:///w.whl",
    ]
    assert all(kwargs["env"]["UV_COMPILE_BYTECODE"] == "1" for _, kwargs in calls)


def test_uv_is_the_shim_resolved_bh_uv_else_path_uv(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BH_UV", "/scratch/tools/uv/0.12.1/t/uv")
    assert stage_mod.UvInstaller().uv == "/scratch/tools/uv/0.12.1/t/uv"
    monkeypatch.setenv("BH_UV", "")
    assert stage_mod.UvInstaller().uv == "uv"
    monkeypatch.delenv("BH_UV")
    assert stage_mod.UvInstaller().uv == "uv"


def test_a_failed_uv_step_refuses(tmp_path: Path) -> None:
    uv = stage_mod.UvInstaller(runner=lambda argv, **kw: subprocess.CompletedProcess(argv, 2))
    with pytest.raises(StageRefused, match="exit 2"):
        uv.venv(tmp_path / "r", "3.12")


def test_the_config_check_runs_the_targets_validate(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[list[str]] = []

    def run(argv, **kwargs):
        seen.append(argv)
        assert kwargs["capture_output"] is True
        return subprocess.CompletedProcess(argv, 75, "said on stdout", "")

    assert stage_mod.release_config_check(runner=run)(tmp_path) == 75
    assert seen == [[str(tmp_path / "bin" / "bh"), "config", "validate"]]
    out = capsys.readouterr()
    assert out.out == "" and "said on stdout" in out.err  # --json keeps stdout clean

    def hang(argv, **kwargs):
        raise subprocess.TimeoutExpired(argv, kwargs["timeout"])

    assert stage_mod.release_config_check(runner=hang)(tmp_path) is None


def test_a_local_wheel_must_be_the_named_version(tmp_path: Path) -> None:
    wheel = make_wheel(tmp_path / "w", "1.0.0")
    (tmp_path / "d").mkdir()
    assert stage_mod.local_wheel(wheel)("1.0.0", tmp_path / "d").read_bytes() == wheel.read_bytes()
    with pytest.raises(StageRefused):
        stage_mod.local_wheel(wheel)("2.0.0", tmp_path / "d")


def _pypi(tmp_path: Path, listed_sha: str | None = None) -> tuple[Path, httpx.Client]:
    from packaging.tags import sys_tags

    platform = next(t.platform for t in sys_tags() if t.platform != "any")
    wheel = make_wheel(tmp_path / "w", "1.0.0", platform=platform)
    pure = make_wheel(tmp_path / "w", "1.0.0", platform="any")
    data = wheel.read_bytes()
    sha = listed_sha or hashlib.sha256(data).hexdigest()
    urls = [
        {
            "filename": pure.name,
            "url": "https://files.example/pure.whl",
            "digests": {"sha256": "0" * 64},
        },
        {
            "filename": wheel.name,
            "url": "https://files.example/plat.whl",
            "digests": {"sha256": sha},
        },
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/json"):
            return httpx.Response(200, json={"urls": urls})
        if request.url.path == "/plat.whl":
            return httpx.Response(200, content=data)
        return httpx.Response(404)

    return wheel, httpx.Client(transport=httpx.MockTransport(handler))


def test_pypi_fetch_takes_this_hosts_platform_wheel(tmp_path: Path) -> None:
    wheel, client = _pypi(tmp_path)
    (tmp_path / "d").mkdir()
    got = stage_mod.pypi_wheel(client_factory=lambda: client)("1.0.0", tmp_path / "d")
    assert got.name == wheel.name and got.read_bytes() == wheel.read_bytes()


def test_pypi_fetch_refuses_a_file_that_differs_from_its_listing(tmp_path: Path) -> None:
    _, client = _pypi(tmp_path, listed_sha="f" * 64)
    (tmp_path / "d").mkdir()
    with pytest.raises(StageRefused, match="does not match"):
        stage_mod.pypi_wheel(client_factory=lambda: client)("1.0.0", tmp_path / "d")


# ---------------------------------------------------------------- the host's catalog


def test_a_non_frame_host_without_the_api_route_has_no_catalog(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from beadhive import host, hq_control_plane

    monkeypatch.setattr(host, "frame_enrolled", lambda: False)
    monkeypatch.setattr(hq_control_plane, "host_route", lambda: "sql")
    assert stage_mod.host_catalog("1.0.0") == CatalogAnswer(None)


def test_a_frame_stages_only_what_release_check_admits(monkeypatch: pytest.MonkeyPatch) -> None:
    from beadhive import host, host_release_check

    monkeypatch.setattr(host, "frame_enrolled", lambda: True)
    row = {
        "version": "1.0.0",
        "measured_digest": "sha256:" + "a" * 64,
        "wheel_sha256": "b" * 64,
        "bundle": b"x",
    }
    admitted = {"admitted": True, "catalog_row": row, "release": {"digest": None}}
    monkeypatch.setattr(host_release_check, "check", lambda requested: admitted)

    answer = stage_mod.host_catalog("1.0.0")

    assert answer.measured_digest == "sha256:" + "a" * 64
    assert answer.artifacts == {"beadhive-1.0.0-py3-none-any.whl": "b" * 64}
    assert "bundle" not in answer.row

    refused = {"admitted": False, "reason": "outside_release_policy", "detail": "no"}
    monkeypatch.setattr(host_release_check, "check", lambda requested: refused)
    with pytest.raises(StageRefused, match="outside_release_policy"):
        stage_mod.host_catalog("1.0.0")


def test_an_api_route_host_needs_one_active_catalog_row(monkeypatch: pytest.MonkeyPatch) -> None:
    from beadhive import host, hq_control_plane, hq_release_catalog_api
    from beadhive.hq_release_catalog import CatalogRow

    monkeypatch.setattr(host, "frame_enrolled", lambda: False)
    monkeypatch.setattr(hq_control_plane, "host_route", lambda: "api")
    monkeypatch.setattr(hq_control_plane, "host_api_plane", lambda: type("P", (), {"port": None}))

    def row(status: str) -> CatalogRow:
        return CatalogRow(
            "beadhive",
            "1.0.0",
            "sha256:" + "a" * 64,
            status,
            "alg",
            "b" * 64,
            "c" * 40,
            b"",
            "",
            1.0,
        )

    rows: list[CatalogRow] = [row("active")]
    monkeypatch.setattr(
        hq_release_catalog_api.ApiReleaseCatalogStore,
        "rows",
        lambda self, version, catalog="beadhive": rows if catalog == "beadhive" else [],
    )
    answer = stage_mod.host_catalog("1.0.0")
    assert answer.measured_digest == "sha256:" + "a" * 64
    assert answer.row["wheel_sha256"] == "b" * 64

    rows.append(row("revoked"))
    with pytest.raises(StageRefused, match="0 active catalog digests"):
        stage_mod.host_catalog("1.0.0")


# ------------------------------------------- per-artifact verification (bh-do0bcq)

_X86 = "x86_64-unknown-linux-gnu"


def _artifact_fx(fx: Fx, *, row_sha: str | None, status: str | None = "active", read: bool = True):
    fx.wheel = make_wheel(fx.wheels, "1.0.0")
    sha = hashlib.sha256(fx.wheel.read_bytes()).hexdigest()
    manifest = {"catalog": "beadhive", "version": "1.0.0"}
    if status is not None:
        manifest["status"] = status
    wheels = {} if row_sha is None else {_X86: sha if row_sha == "match" else row_sha}
    fx.answer = CatalogAnswer(manifest, None, {}, wheels, read)


def test_a_matching_artifact_row_seals_verified(fx: Fx) -> None:
    _artifact_fx(fx, row_sha="match")
    fx.stage("1.0.0")
    assert fx.seal("1.0.0")["artifact_verified"] is True


def test_an_artifact_row_that_differs_is_refused_and_nothing_is_sealed(fx: Fx) -> None:
    _artifact_fx(fx, row_sha="0" * 64)
    with pytest.raises(StageRefused, match="artifact row holds"):
        fx.stage("1.0.0")
    assert not (fx.home / "releases" / "1.0.0").exists()
    assert not (fx.home / "releases" / "1.0.0.installing").exists()


def test_a_missing_artifact_row_stages_unverified_with_a_warning(fx: Fx) -> None:
    _artifact_fx(fx, row_sha=None)
    fx.stage("1.0.0")
    assert fx.seal("1.0.0")["artifact_verified"] is False
    assert any("holds no row" in w for w in fx.warnings)


def test_unreadable_artifact_rows_stage_unverified(fx: Fx) -> None:
    _artifact_fx(fx, row_sha=None, read=False)
    fx.stage("1.0.0")
    assert fx.seal("1.0.0")["artifact_verified"] is False
    assert any("could not be read" in w for w in fx.warnings)


def test_a_revoked_manifest_row_is_refused_even_with_a_matching_artifact(fx: Fx) -> None:
    _artifact_fx(fx, row_sha="match", status="revoked")
    with pytest.raises(StageRefused, match="not active"):
        fx.stage("1.0.0")
    assert not (fx.home / "releases" / "1.0.0").exists()


def test_a_manifest_row_without_a_status_is_refused(fx: Fx) -> None:
    _artifact_fx(fx, row_sha="match", status=None)
    with pytest.raises(StageRefused, match="not active"):
        fx.stage("1.0.0")


def test_frame_unreadable_artifact_rows_refuse_and_leave_nothing(fx: Fx) -> None:
    fx.frame = True
    _artifact_fx(fx, row_sha=None, read=False)
    with pytest.raises(StageRefused, match="could not be read"):
        fx.stage("1.0.0")
    assert not (fx.home / "releases" / "1.0.0").exists()
    assert not (fx.home / "releases" / "1.0.0.installing").exists()


def test_frame_missing_row_at_an_attested_version_refuses(fx: Fx) -> None:
    fx.frame = True
    _artifact_fx(fx, row_sha=None)
    with pytest.raises(StageRefused, match="holds no row"):
        fx.stage("1.0.0")
    assert not (fx.home / "releases" / "1.0.0").exists()
    assert not (fx.home / "releases" / "1.0.0.installing").exists()


def test_frame_missing_row_below_first_attested_seals_false(fx: Fx) -> None:
    fx.frame = True
    fx.wheel = make_wheel(fx.wheels, "0.43.0")
    fx.answer = CatalogAnswer({"version": "0.43.0", "status": "active"}, None, {}, {}, True)
    fx.stage("0.43.0")
    assert fx.seal("0.43.0")["artifact_verified"] is False


def test_frame_unreadable_rows_refuse_even_below_first_attested(fx: Fx) -> None:
    fx.frame = True
    fx.wheel = make_wheel(fx.wheels, "0.43.0")
    fx.answer = CatalogAnswer({"version": "0.43.0", "status": "active"}, None, {}, {}, False)
    with pytest.raises(StageRefused, match="could not be read"):
        fx.stage("0.43.0")
    assert not (fx.home / "releases" / "0.43.0").exists()
    assert not (fx.home / "releases" / "0.43.0.installing").exists()


def test_frame_matching_row_seals_true(fx: Fx) -> None:
    fx.frame = True
    _artifact_fx(fx, row_sha="match")
    fx.stage("1.0.0")
    assert fx.seal("1.0.0")["artifact_verified"] is True


def test_a_duplicate_on_the_hosts_target_refuses_but_another_target_does_not(fx: Fx) -> None:
    fx.wheel = make_wheel(fx.wheels, "1.0.0")
    sha = hashlib.sha256(fx.wheel.read_bytes()).hexdigest()
    manifest = {"version": "1.0.0", "status": "active"}
    fx.answer = CatalogAnswer(manifest, None, {}, {}, True, frozenset({_X86}))
    with pytest.raises(StageRefused, match="more than one active"):
        fx.stage("1.0.0")
    other = frozenset({"aarch64-apple-darwin"})
    fx.answer = CatalogAnswer(manifest, None, {}, {_X86: sha}, True, other)
    fx.stage("1.0.0")
    assert fx.seal("1.0.0")["artifact_verified"] is True


def test_no_catalog_never_seals_verified(fx: Fx) -> None:
    fx.wheel = make_wheel(fx.wheels, "1.0.0")
    fx.stage("1.0.0")
    assert fx.seal("1.0.0")["artifact_verified"] is False


def _api_host(monkeypatch: pytest.MonkeyPatch, manifest: list, artifact: list) -> None:
    from beadhive import host, hq_control_plane, hq_release_catalog_api

    monkeypatch.setattr(host, "frame_enrolled", lambda: False)
    monkeypatch.setattr(hq_control_plane, "host_route", lambda: "api")
    monkeypatch.setattr(hq_control_plane, "host_api_plane", lambda: type("P", (), {"port": None}))
    monkeypatch.setattr(
        hq_release_catalog_api.ApiReleaseCatalogStore,
        "rows",
        lambda self, version, catalog="beadhive": (
            manifest
            if catalog == "beadhive"
            else artifact
            if catalog.endswith("x86-64-unknown-linux-gnu") and "wheel-x86" in catalog
            else []
        ),
    )


def _crow(catalog: str, status: str, sha: str):
    from beadhive.hq_release_catalog import CatalogRow

    return CatalogRow(
        catalog, "1.0.0", "sha256:" + "a" * 64, status, "alg", sha, "c" * 40, b"", "", 1.0
    )


def test_api_host_artifact_row_active_but_manifest_revoked_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    art = "beadhive-artifact-wheel-" + _X86.replace("_", "-")
    _api_host(
        monkeypatch,
        [_crow("beadhive", "active", "b" * 64), _crow("beadhive", "revoked", "b" * 64)],
        [_crow(art, "active", "d" * 64)],
    )
    with pytest.raises(StageRefused, match="0 active catalog digests"):
        stage_mod.host_catalog("1.0.0")


def test_api_host_reads_the_active_artifact_row_for_this_target(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    art = "beadhive-artifact-wheel-" + _X86.replace("_", "-")
    _api_host(
        monkeypatch, [_crow("beadhive", "active", "b" * 64)], [_crow(art, "active", "d" * 64)]
    )
    answer = stage_mod.host_catalog("1.0.0")
    assert answer.wheels == {_X86: "d" * 64} and answer.wheels_read


def test_api_host_unreadable_artifact_rows_degrade_not_refuse(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from beadhive import hq_release_catalog_api

    _api_host(monkeypatch, [_crow("beadhive", "active", "b" * 64)], [])

    def rows(self, version, catalog="beadhive"):
        if catalog != "beadhive":
            raise RuntimeError("hq down")
        return [_crow("beadhive", "active", "b" * 64)]

    monkeypatch.setattr(hq_release_catalog_api.ApiReleaseCatalogStore, "rows", rows)
    answer = stage_mod.host_catalog("1.0.0")
    assert answer.wheels == {} and not answer.wheels_read


def _frame_rows(monkeypatch: pytest.MonkeyPatch, listing) -> None:
    """A frame whose release-check admits 1.0.0 (digest a*64) and whose artifact listing is
    *listing(catalog)*."""
    from beadhive import host, host_release_check

    monkeypatch.setattr(host, "frame_enrolled", lambda: True)
    row = {"version": "1.0.0", "measured_digest": "sha256:" + "a" * 64, "wheel_sha256": "b" * 64}
    admitted = {"admitted": True, "catalog_row": row, "release": {"digest": None}}
    monkeypatch.setattr(host_release_check, "check", lambda requested: admitted)
    monkeypatch.setattr(host_release_check, "artifact_listing", listing)


_ART = "beadhive-artifact-wheel-x86-64-unknown-linux-gnu"


def _listing_row(sha: str, digest: str = "sha256:" + "a" * 64, status: str = "active") -> dict:
    return {
        "catalog": _ART,
        "version": "1.0.0",
        "measured_digest": digest,
        "status": status,
        "algorithm": "alg",
        "wheel_sha256": sha,
        "commit": "c" * 40,
        "recorded_at": 1.0,
    }


def _only_art(rows: list[dict]):
    return lambda catalog: rows if catalog == _ART else []


def test_frame_path_reads_the_active_row_through_artifact_listing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _frame_rows(monkeypatch, _only_art([_listing_row("d" * 64)]))
    answer = stage_mod.host_catalog("1.0.0")
    assert answer.wheels == {_X86: "d" * 64} and answer.wheels_read


def test_frame_path_ignores_a_row_bound_to_another_digest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rows = [_listing_row("e" * 64, digest="sha256:" + "f" * 64), _listing_row("d" * 64)]
    _frame_rows(monkeypatch, _only_art(rows))
    answer = stage_mod.host_catalog("1.0.0")
    assert answer.wheels == {_X86: "d" * 64} and not answer.wheel_duplicates


def test_frame_path_flags_a_duplicate_active_row_for_the_target(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _frame_rows(monkeypatch, _only_art([_listing_row("d" * 64), _listing_row("e" * 64)]))
    answer = stage_mod.host_catalog("1.0.0")
    assert answer.wheel_duplicates == frozenset({_X86}) and _X86 not in answer.wheels


def test_frame_path_unreadable_listing_is_reported_unread(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def boom(catalog: str) -> list:
        raise RuntimeError("hq down")

    _frame_rows(monkeypatch, boom)
    answer = stage_mod.host_catalog("1.0.0")
    assert answer.wheels == {} and not answer.wheels_read


# ---------------------------------------------------------------- never destroy a sealed release


def _record(home: Path, frm: str, to: str, state: str = "confirmed") -> None:
    record = {
        "format": 1,
        "nonce": "0123456789abcdef0123456789abcdef",
        "from": frm,
        "to": to,
        "started_at": "2026-12-04T19:40:00Z",
        "gate_s": 600,
        "attempt": {"n": 1, "ready": None},
        "failures": 0,
        "state": state,
        "reason": None,
    }
    (home / "switch.json").write_text(json.dumps(record), encoding="utf-8")


def test_a_marker_beside_a_sealed_current_only_removes_the_marker(fx: Fx) -> None:
    fx.wheel = make_wheel(fx.wheels, "1.0.0")
    fx.stage("1.0.0")
    os.symlink("releases/1.0.0", fx.home / "current")
    seal = fx.seal("1.0.0")
    (fx.home / "releases" / "1.0.0.installing").touch()
    calls = len(fx.installer.calls)

    assert fx.stage("1.0.0").outcome == "already-staged"

    assert fx.seal("1.0.0") == seal
    assert (fx.home / "releases" / "1.0.0" / "bin" / "bh").exists()
    assert not (fx.home / "releases" / "1.0.0.installing").exists()
    assert len(fx.installer.calls) == calls


def _leftover(fx: Fx, version: str) -> Path:
    leftover = fx.home / "releases" / version
    (leftover / "bin").mkdir(parents=True)
    (leftover / "bin" / "bh").write_text("half", encoding="utf-8")
    (leftover / ".inuse").touch()
    (fx.home / "releases" / f"{version}.installing").touch()
    fx.wheel = make_wheel(fx.wheels, version)
    return leftover


@pytest.mark.parametrize(
    "how",
    [
        "current",
        "previous",
        "absolute current",
        "absolute previous",
        "from",
        "to",
        "unreadable",
        "future seal",
        "seal unreadable",
    ],
)
def test_an_unsealed_leftover_that_is_in_play_is_never_removed(fx: Fx, how: str) -> None:
    leftover = _leftover(fx, "1.0.0")
    if how in ("current", "previous"):
        os.symlink("releases/1.0.0", fx.home / how)
    elif how.startswith("absolute "):
        # Not the canonical relative link, but it still names this very directory.
        os.symlink(leftover, fx.home / how.split()[1])
    elif how == "future seal":
        (leftover / ".bh-release").write_text('{"format": 2, "version": "1.0.0"}')
    elif how == "seal unreadable":
        (leftover / ".bh-release").mkdir()  # exists, cannot be read as a file (EISDIR)
    elif how == "from":
        _record(fx.home, "1.0.0", "2.0.0", "pending")
    elif how == "to":
        _record(fx.home, "0.9.0", "1.0.0", "rolled-back")
    else:
        (fx.home / "switch.json").write_text("not json", encoding="utf-8")

    with pytest.raises(StageRefused, match="will not be removed"):
        fx.stage("1.0.0")
    assert (leftover / "bin" / "bh").read_text() == "half"
    assert fx.installer.calls == []


def test_an_unsealed_leftover_in_use_is_never_removed(fx: Fx) -> None:
    leftover = _leftover(fx, "1.0.0")
    fd = os.open(leftover / ".inuse", os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_SH)
        with pytest.raises(StageRefused, match="in use"):
            fx.stage("1.0.0")
    finally:
        os.close(fd)
    assert (leftover / "bin" / "bh").read_text() == "half"
    assert fx.stage("1.0.0").outcome == "staged"  # once nothing runs it


def test_a_refusal_after_install_removes_the_built_tree(fx: Fx) -> None:
    catalogued = make_wheel(fx.wheels / "real", "1.0.0")
    fx.answer = fx.catalogued(catalogued)
    fx.wheel = make_wheel(fx.wheels / "tampered", "1.0.0", body="VALUE = 2\n")

    with pytest.raises(StageRefused, match="measured-digest mismatch"):
        fx.stage("1.0.0")
    assert sorted(p.name for p in (fx.home / "releases").iterdir()) == ["1.0.0.lock"]


def test_the_seal_is_world_readable(fx: Fx) -> None:
    fx.wheel = make_wheel(fx.wheels, "1.0.0")
    fx.stage("1.0.0")
    mode = (fx.home / "releases" / "1.0.0" / ".bh-release").stat().st_mode & 0o777
    assert mode == 0o644


def test_stage_writes_nothing_outside_releases(fx: Fx) -> None:
    fx.wheel = make_wheel(fx.wheels, "1.0.0")
    fx.stage("1.0.0")
    os.symlink("releases/1.0.0", fx.home / "current")
    _record(fx.home, "0.9.0", "1.0.0")
    before = {
        p.name: (p.is_symlink(), p.stat(follow_symlinks=False).st_mtime_ns)
        for p in fx.home.iterdir()
        if p.name != "releases"
    }
    fx.wheel = make_wheel(fx.wheels, "2.0.0")

    fx.stage("2.0.0")

    after = {
        p.name: (p.is_symlink(), p.stat(follow_symlinks=False).st_mtime_ns)
        for p in fx.home.iterdir()
        if p.name != "releases"
    }
    assert after == before
    assert os.readlink(fx.home / "current") == "releases/1.0.0"


def test_the_stage_module_never_names_the_switch_files() -> None:
    """Static guard: stage reaches no switch.json, switch.lock, previous or launcher/, and names
    ``current`` only to read the pointer (through the reader)."""
    import ast

    tree = ast.parse(Path(stage_mod.__file__).read_text(encoding="utf-8"))
    parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    strings = [
        n for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)
    ]
    forbidden = {"switch.json", "switch.lock", "previous", "launcher", "bh-host-launch"}
    assert not [n.value for n in strings if n.value in forbidden or n.value.startswith("launcher/")]
    for node in (n for n in strings if n.value == "current"):
        call = parents[parents[node]]  # home / "current" -> the call it is passed to
        assert isinstance(call, ast.Call) and getattr(call.func, "attr", "") == "read_pointer"


def test_the_stage_command_reports_an_os_error_as_a_json_refusal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from typer.testing import CliRunner

    from beadhive import host_cli

    def broken(*args: Any, **kwargs: Any) -> Any:
        raise PermissionError(13, "Permission denied", str(tmp_path / "releases"))

    monkeypatch.setenv("BH_HOME", str(tmp_path))
    monkeypatch.setattr(stage_mod, "default_seams", lambda **kwargs: None)
    monkeypatch.setattr(stage_mod, "stage", broken)

    result = CliRunner().invoke(host_cli.app, ["runtime", "stage", "1.0.0", "--json"])

    assert result.exit_code == 1, result.output
    payload = json.loads(result.stdout)
    assert payload["outcome"] == "refused"
    assert payload["version"] == "1.0.0"
    assert "Permission denied" in payload["reason"]


def _adopted_current(fx: Fx, *, allow: bool | None) -> None:
    """1.0.0 staged and pointed at, its seal as adopt leaves it (flag set, or absent/false)."""
    fx.wheel = make_wheel(fx.wheels, "1.0.0")
    fx.stage("1.0.0")
    if allow is not None:
        seal = fx.seal("1.0.0")
        stage_mod.write_seal(
            fx.home / "releases" / "1.0.0", {**seal, "allow_unverified_launcher": allow}
        )
    os.symlink("releases/1.0.0", fx.home / "current")
    fx.wheel = make_wheel(fx.wheels, "2.0.0")


def test_allow_unverified_launcher_is_carried_on_a_non_frame_host(fx: Fx) -> None:
    from beadhive import host_runtime_adopt

    _adopted_current(fx, allow=True)
    fx.stage("2.0.0")
    seal = fx.seal("2.0.0")
    jsonschema.Draft202012Validator(_SEAL_SCHEMA).validate(seal)
    assert seal["allow_unverified_launcher"] is True
    # What confirm's launcher rule then decides: the unverified new seal is admitted.
    assert seal["artifact_verified"] is False
    assert host_runtime_adopt.admits_launcher(seal, frame=False)


def test_allow_unverified_launcher_is_never_added_on_a_frame(fx: Fx) -> None:
    _adopted_current(fx, allow=True)
    fx.frame = True
    fx.stage("2.0.0")
    assert "allow_unverified_launcher" not in fx.seal("2.0.0")


@pytest.mark.parametrize("allow", [None, False])
def test_allow_unverified_launcher_is_not_added_when_current_lacks_it(
    fx: Fx, allow: bool | None
) -> None:
    _adopted_current(fx, allow=allow)
    fx.stage("2.0.0")
    assert "allow_unverified_launcher" not in fx.seal("2.0.0")


def test_allow_unverified_launcher_is_not_carried_without_a_current(fx: Fx) -> None:
    fx.wheel = make_wheel(fx.wheels, "1.0.0")
    fx.stage("1.0.0")
    assert "allow_unverified_launcher" not in fx.seal("1.0.0")
