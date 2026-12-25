"""The pinned toolchain manifest, its installer and its drift check (bh-pyti0i).

No network: artifacts are fixture bytes served through ``file://`` URLs (urllib handles them) or an
injected fetcher, so a tampered file proves the installer refuses a digest mismatch.
"""

from __future__ import annotations

import base64
import hashlib
import io
import re
import tarfile
import tomllib
from pathlib import Path

import pytest
from scripts import check_toolchain_manifest as drift
from scripts import install_toolchain as installer

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "scripts" / "toolchain.toml"

# The real-tree tests read the manifest and the two files it must agree with.
pytestmark = pytest.mark.reads_repo(paths=["scripts/toolchain.toml", ".mise.toml", "flake.nix"])


def _manifest() -> dict:
    return installer.load_manifest(MANIFEST)


# ---------------------------------------------------------------- the real tree


def test_real_tree_is_consistent() -> None:
    assert drift.check(ROOT) == []


def test_every_tool_pins_both_linux_architectures_and_a_digest() -> None:
    for name, tool in _manifest()["tools"].items():
        platforms = tool["platforms"]
        assert set(platforms) in ({"linux-x86_64", "linux-aarch64"}, {"any"}), name
        for entry in platforms.values():
            assert "sha256" in entry or "integrity" in entry, name
        assert tool["source"], name


def test_default_tools_cover_the_hosted_lane_set() -> None:
    manifest = _manifest()
    default = installer.select_tools(manifest, [], False)
    assert {"uv", "just", "bd", "dolt", "osv-scanner", "jq", "markdownlint-cli2"} == set(default)
    assert "bubblewrap" in manifest["notes"]
    assert "cargo-deny" in installer.select_tools(manifest, [], True)


def test_no_pants_entry() -> None:
    manifest = _manifest()
    assert not [k for k in (*manifest["tools"], *manifest["notes"]) if "pants" in k.lower()]
    urls = [e["url"] for t in manifest["tools"].values() for e in t["platforms"].values()]
    assert not [u for u in urls if "pants" in u.lower()]


def test_mise_pins_uv_and_just_to_the_manifest() -> None:
    mise = tomllib.loads((ROOT / ".mise.toml").read_text(encoding="utf-8"))["tools"]
    tools = _manifest()["tools"]
    assert mise["uv"] == tools["uv"]["version"]
    assert mise["just"] == tools["just"]["version"]


# ---------------------------------------------------------------- planted drift (tmp copies)


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    (tmp_path / "scripts").mkdir()
    for rel in ("scripts/toolchain.toml", ".mise.toml", "flake.nix"):
        (tmp_path / rel).write_text((ROOT / rel).read_text(encoding="utf-8"), encoding="utf-8")
    return tmp_path


def _edit(path: Path, old: str, new: str) -> None:
    text = path.read_text(encoding="utf-8")
    assert old in text, old
    path.write_text(text.replace(old, new, 1), encoding="utf-8")


def test_copy_of_the_real_tree_is_clean(tree: Path) -> None:
    assert drift.check(tree) == []


def test_drift_when_mise_disagrees(tree: Path) -> None:
    _edit(tree / ".mise.toml", 'just = "1.54.0"', 'just = "1.53.0"')
    assert any("just" in e and "1.53.0" in e for e in drift.check(tree))


def test_drift_when_mise_reverts_uv_to_latest(tree: Path) -> None:
    _edit(tree / ".mise.toml", 'uv = "0.12.1"', 'uv = "latest"')
    assert any("uv" in e and "latest" in e for e in drift.check(tree))


def test_floating_mise_is_allowed_only_where_the_manifest_says_so(tree: Path) -> None:
    mise = (tree / ".mise.toml").read_text(encoding="utf-8")
    assert '"npm:markdownlint-cli2" = "latest"' in mise  # floating and allowed
    assert drift.check(tree) == []


def test_mise_floating_cannot_disable_the_check_for_a_non_npm_tool(tree: Path) -> None:
    _edit(tree / ".mise.toml", 'uv = "0.12.1"', 'uv = "latest"')
    assert any("uv" in e for e in drift.check(tree))
    _edit(tree / "scripts" / "toolchain.toml", "[tools.uv]\n", "[tools.uv]\nmise_floating = true\n")
    assert any("uv" in e and "latest" in e for e in drift.check(tree))


def test_version_check_is_word_bounded() -> None:
    assert installer.version_in("bd version 1.3.4 (abc)", "1.3.4")
    assert installer.version_in("markdownlint-cli2 v0.23.2 (markdownlint v0.40.0)", "0.23.2")
    assert not installer.version_in("bd version 1.3.40", "1.3.4")
    assert not installer.version_in("bd version 1.3.4.1", "1.3.4")
    assert not installer.version_in("bd version 21.3.4", "1.3.4")
    assert installer.version_in("git version 2.55.0\n", "2.55.0")


def test_drift_when_flake_hash_changes(tree: Path) -> None:
    flake = (tree / "flake.nix").read_text(encoding="utf-8")
    sri = re.search(r'asset = "dolt-linux-amd64\.tar\.gz";\s*hash = "(sha256-[^"]+)"', flake)
    assert sri
    other = "sha256-" + base64.b64encode(b"\x01" * 32).decode()
    _edit(tree / "flake.nix", sri.group(1), other)
    assert any("dolt linux-x86_64" in e and "flake.nix" in e for e in drift.check(tree))


def test_drift_when_flake_version_moves(tree: Path) -> None:
    flake = (tree / "flake.nix").read_text(encoding="utf-8")
    moved = flake.replace("beads_1.3.4_", "beads_1.3.5_").replace(
        'stable = "1.3.4";', 'stable = "1.3.5";'
    )
    (tree / "flake.nix").write_text(moved, encoding="utf-8")
    assert any("flake.nix beads is '1.3.5'" in e for e in drift.check(tree))


def test_drift_when_manifest_digest_is_edited(tree: Path) -> None:
    bd = "175c26904bde3ff9168d2282ff6b56f17b17f60c22fa5acb3dacc9fb3465303a"
    _edit(tree / "scripts/toolchain.toml", bd, "0" * 64)
    assert any("bd linux-x86_64" in e for e in drift.check(tree))


def test_drift_rejects_a_malformed_digest_and_a_pants_entry(tree: Path) -> None:
    manifest = tree / "scripts/toolchain.toml"
    _edit(manifest, "9f831cfb5d03a5093c0810091a7bd3b5e4724a1288cbe5718d8ce8cef2590adf", "XYZ")
    _edit(manifest, '[tools.just]\nversion = "1.54.0"', '[tools.just]\nversion = "1.53.0"')
    errors = drift.check(tree)
    assert any("cargo-deny linux-x86_64" in e and "not 64" in e for e in errors)
    assert any("just linux-x86_64" in e and "url" in e for e in errors)
    with (tree / "scripts/toolchain.toml").open("a", encoding="utf-8") as handle:
        handle.write('\n[tools.scie-pants]\nversion = "0.13.2"\nsource = "x"\n')
    assert any("scie-pants" in e and "Pants" in e for e in drift.check(tree))


def test_drift_main_exits_nonzero_on_disagreement(tree: Path) -> None:
    assert drift.main(["--root", str(tree)]) == 0
    _edit(tree / ".mise.toml", 'jq = "1.8.2"', 'jq = "1.7.1"')
    assert drift.main(["--root", str(tree)]) == 1


# ---------------------------------------------------------------- the installer


def _targz(members: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o755
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def _script(version: str) -> bytes:
    return f"#!/bin/sh\necho 'fake {version}'\n".encode()


def _fixture(tmp_path: Path, *, tamper: bool = False) -> tuple[Path, dict[str, bytes]]:
    """A manifest with an archive tool and a binary tool, pinned to the GOOD bytes."""
    served = {
        "arch.tgz": _targz({"fa-1.0/fa": _script("1.0"), "fa-1.0/other": b"x"}),
        "fb": _script("2.0"),
    }
    lines = ["schema = 1"]
    lines += [
        "[tools.fa]", 'version = "1.0"', 'kind = "archive"', "default = true",
        'version_cmd = ["fa", "--version"]', 'source = "fixture"',
        "[tools.fa.platforms.linux-x86_64]", f'url = "{(tmp_path / "arch.tgz").as_uri()}"',
        f'sha256 = "{hashlib.sha256(served["arch.tgz"]).hexdigest()}"', 'extract = ["fa-1.0/fa"]',
        "[tools.fb]", 'version = "2.0"', 'kind = "binary"', "default = true",
        'version_cmd = ["fb", "--version"]', 'source = "fixture"',
        "[tools.fb.platforms.linux-x86_64]", f'url = "{(tmp_path / "fb").as_uri()}"',
        f'sha256 = "{hashlib.sha256(served["fb"]).hexdigest()}"', 'install_as = "fb"',
    ]  # fmt: skip
    manifest = tmp_path / "m.toml"
    manifest.write_text("\n".join(lines) + "\n", encoding="utf-8")
    for name, data in served.items():
        (tmp_path / name).write_bytes(data)
    if tamper:
        (tmp_path / "arch.tgz").write_bytes(_targz({"fa-1.0/fa": b"#!/bin/sh\necho evil\n"}))
    return manifest, served


def test_installer_installs_pinned_tools_end_to_end(tmp_path: Path) -> None:
    manifest, _ = _fixture(tmp_path)
    prefix = tmp_path / "out" / "bin"
    rc = installer.main(["--manifest", str(manifest), "--prefix", str(prefix), "--arch", "x86_64"])
    assert rc == 0
    assert sorted(p.name for p in prefix.iterdir()) == ["fa", "fb"]  # only the named member
    assert all(p.stat().st_mode & 0o111 for p in prefix.iterdir())


def test_installer_refuses_a_tampered_archive_and_installs_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    manifest, _ = _fixture(tmp_path, tamper=True)
    prefix = tmp_path / "out" / "bin"
    rc = installer.main(
        ["--manifest", str(manifest), "--prefix", str(prefix), "--arch", "x86_64"],
        sleep=lambda _s: None,
    )
    assert rc == 1
    err = capsys.readouterr().err
    assert "sha256 mismatch" in err and "fa 1.0" in err
    assert not (prefix / "fa").exists()


def test_installer_refuses_a_tampered_binary(tmp_path: Path) -> None:
    manifest, _ = _fixture(tmp_path)
    (tmp_path / "fb").write_bytes(b"#!/bin/sh\necho evil\n")
    prefix = tmp_path / "out" / "bin"
    with pytest.raises(installer.DigestMismatch):
        installer.install(
            installer.load_manifest(manifest),
            ["fb"],
            "x86_64",
            prefix,
            installer.http_fetch,
            sleep=lambda _s: None,
        )
    assert not (prefix / "fb").exists()


def test_installer_uses_the_injected_fetcher_and_checks_the_version(tmp_path: Path) -> None:
    manifest_path, served = _fixture(tmp_path)
    manifest = installer.load_manifest(manifest_path)
    seen: list[str] = []

    def fetch(url: str, dest: Path) -> None:
        seen.append(url)
        dest.write_bytes(served["fb"])

    prefix = tmp_path / "p"
    lines = installer.install(manifest, ["fb"], "x86_64", prefix, fetch)
    assert lines == ["fb 2.0: fake 2.0"] and len(seen) == 1
    manifest["tools"]["fb"]["version"] = "9.9"  # the binary reports 2.0, not the pin
    with pytest.raises(installer.ToolchainError, match="expected version 9.9"):
        installer.install(manifest, ["fb"], "x86_64", prefix, fetch)


def test_installer_refuses_an_entry_with_no_digest(tmp_path: Path) -> None:
    artifact = tmp_path / "a"
    artifact.write_bytes(b"x")
    with pytest.raises(installer.DigestMismatch, match="no digest"):
        installer.verify_digest(artifact, {"url": "u"}, "t")


def test_npm_integrity_is_verified_as_sha512(tmp_path: Path) -> None:
    artifact = tmp_path / "a.tgz"
    artifact.write_bytes(b"package-bytes")
    good = "sha512-" + base64.b64encode(hashlib.sha512(b"package-bytes").digest()).decode()
    installer.verify_digest(artifact, {"integrity": good}, "t")
    artifact.write_bytes(b"tampered")
    with pytest.raises(installer.DigestMismatch, match="integrity mismatch"):
        installer.verify_digest(artifact, {"integrity": good}, "t")


def test_archive_extraction_never_trusts_unnamed_or_traversing_members(tmp_path: Path) -> None:
    archive = tmp_path / "a.tgz"
    archive.write_bytes(_targz({"../../escape": b"x", "d/ok": b"y"}))
    with pytest.raises(installer.ToolchainError, match="not found"):
        installer.extract_member(archive, "missing", tmp_path)
    out = tmp_path / "out"
    out.mkdir()
    assert installer.extract_member(archive, "d/ok", out) == out / "ok"
    assert not (tmp_path.parent / "escape").exists()


def test_unknown_tool_and_arch_are_refused() -> None:
    with pytest.raises(installer.ToolchainError, match="unknown tool"):
        installer.select_tools(_manifest(), ["pants"], False)
    with pytest.raises(installer.ToolchainError, match="unsupported architecture"):
        installer.detect_arch("riscv64")
    assert installer.detect_arch("arm64") == "aarch64"


def _retry_fixture(tmp_path: Path) -> tuple[dict, bytes]:
    manifest_path, served = _fixture(tmp_path)
    return installer.load_manifest(manifest_path), served["fb"]


def test_a_truncated_download_is_retried_then_succeeds(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    manifest, good = _retry_fixture(tmp_path)
    calls: list[int] = []
    sleeps: list[float] = []

    def fetch(url: str, dest: Path) -> None:
        assert not dest.exists()  # the bad file was deleted before the re-download
        calls.append(1)
        dest.write_bytes(good[:3] if len(calls) < 3 else good)  # truncated twice, then whole

    lines = installer.install(
        manifest, ["fb"], "x86_64", tmp_path / "p", fetch, sleep=sleeps.append
    )
    assert lines == ["fb 2.0: fake 2.0"] and len(calls) == 3
    assert sleeps == [2.0, 4.0]
    err = capsys.readouterr().err
    assert err.count("re-downloading") == 2 and "sha256 mismatch" in err


def test_a_persistent_mismatch_fails_closed_after_the_bound(tmp_path: Path) -> None:
    manifest, good = _retry_fixture(tmp_path)
    calls: list[int] = []
    sleeps: list[float] = []

    def fetch(url: str, dest: Path) -> None:
        calls.append(1)
        dest.write_bytes(good[:3])

    prefix = tmp_path / "p"
    with pytest.raises(installer.DigestMismatch, match="sha256 mismatch"):
        installer.install(manifest, ["fb"], "x86_64", prefix, fetch, sleep=sleeps.append)
    assert len(calls) == installer.DOWNLOAD_ATTEMPTS
    assert len(sleeps) == installer.DOWNLOAD_ATTEMPTS - 1
    assert not (prefix / "fb").exists()


def test_the_pinned_digest_is_verified_on_every_attempt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manifest, good = _retry_fixture(tmp_path)
    verified: list[int] = []
    real = installer.verify_digest

    def spy(path: Path, entry: dict, what: str) -> None:
        verified.append(1)
        real(path, entry, what)

    monkeypatch.setattr(installer, "verify_digest", spy)
    seq = iter([b"bad", b"worse", good])
    installer.install(
        manifest,
        ["fb"],
        "x86_64",
        tmp_path / "p",
        lambda url, dest: dest.write_bytes(next(seq)),
        sleep=lambda _s: None,
    )
    assert len(verified) == 3


def test_a_failed_fetch_is_not_retried_as_a_mismatch(tmp_path: Path) -> None:
    manifest, _ = _retry_fixture(tmp_path)

    def fetch(url: str, dest: Path) -> None:
        raise OSError("connection reset")

    with pytest.raises(OSError, match="connection reset"):
        installer.install(manifest, ["fb"], "x86_64", tmp_path / "p", fetch, sleep=lambda _s: None)


def _apt_runner(failures: int, sleeps: list[float]):
    calls: list[list[str]] = []

    def run(cmd: list[str], **_kw: object) -> None:
        calls.append(cmd)
        if len(calls) <= failures:
            raise installer.subprocess.CalledProcessError(100, cmd)

    return calls, run


def test_apt_update_failure_is_retried_with_backoff_then_succeeds(
    capsys: pytest.CaptureFixture[str],
) -> None:
    sleeps: list[float] = []
    calls, run = _apt_runner(2, sleeps)
    installer.apt_with_retry(["apt-get", "update"], sleep=sleeps.append, run=run)
    assert len(calls) == 3 and sleeps == [2.0, 4.0]
    assert capsys.readouterr().err.count("exit 100") == 2


def test_apt_failure_is_bounded_then_a_clear_error() -> None:
    sleeps: list[float] = []
    calls, run = _apt_runner(99, sleeps)
    with pytest.raises(installer.ToolchainError, match="failed after 4 attempts"):
        installer.apt_with_retry(["apt-get", "update"], sleep=sleeps.append, run=run)
    assert len(calls) == installer.APT_ATTEMPTS
    assert sleeps == [2.0, 4.0, 8.0]


#: The fence step's retry() function is read from the composite action itself.
_READS_SETUP_ACTION = pytest.mark.reads_repo(paths=[".github/actions/validate-setup/action.yml"])


def _setup_retry_function() -> str:
    import yaml  # local: only this test needs it

    action = yaml.safe_load(
        (
            Path(__file__).resolve().parent.parent / ".github/actions/validate-setup/action.yml"
        ).read_text(encoding="utf-8")
    )
    run = next(s["run"] for s in action["runs"]["steps"] if "retry()" in s.get("run", ""))
    match = re.search(r"^        ?retry\(\) \{.*?^\}$", run, re.S | re.M) or re.search(
        r"^retry\(\) \{.*?^\}$", run, re.S | re.M
    )
    assert match, "retry() missing from the fence step"
    assert "retry sudo apt-get update" in run and "retry sudo DEBIAN_FRONTEND" in run
    return match.group(0)


def _run_retry(tmp_path: Path, failures: int) -> tuple[int, str]:
    import subprocess

    script = (
        f'sleep() {{ echo "sleep $1"; }}\nn=0\n'
        f"flaky() {{ n=$((n+1)); [ $n -gt {failures} ]; }}\n"
        f'{_setup_retry_function()}\nretry flaky; echo "rc=$? calls=$n"\n'
    )
    done = subprocess.run(
        ["bash", "-c", script], capture_output=True, text=True, check=False, cwd=tmp_path
    )
    return done.returncode, done.stdout + done.stderr


@_READS_SETUP_ACTION
def test_the_setup_action_retries_apt_with_backoff_then_succeeds(tmp_path: Path) -> None:
    _, out = _run_retry(tmp_path, 2)
    assert "rc=0 calls=3" in out and "sleep 2" in out and "sleep 4" in out
    assert out.count("retry ") == 2


@_READS_SETUP_ACTION
def test_the_setup_action_apt_retry_is_bounded_then_fails_loudly(tmp_path: Path) -> None:
    _, out = _run_retry(tmp_path, 99)
    assert "rc=1 calls=4" in out and "failed after 4 attempts" in out


# ---------------------------------------------------------------- the bd test binary (bh-2jtgy2)


def test_the_bd_test_binary_never_moves_the_production_pin() -> None:
    tools = _manifest()["tools"]
    # [tools.bd] is the STABLE toolchain's bd (flake.nix beadsChannel.stable): 1.3.4, bh-evydg6
    assert tools["bd"]["version"] == "1.3.4"
    test = tools["bd-test"]
    assert test["version"] == "1.4.2"  # the latest toolchain's bd, as a test binary
    assert test["own_prefix"] == "bd-test-1.4.2" and not test.get("default", False)
    assert test["flake"] == "beads-latest" and "mise" not in test
    manifest = _manifest()
    assert "bd-test" not in installer.select_tools(manifest, [], False)
    assert "bd-test" not in installer.select_tools(manifest, [], True)  # --all skips it
    assert installer.select_tools(manifest, ["bd-test"], False) == ["bd-test"]


def test_own_prefix_installs_into_its_own_directory_never_the_prefix(tmp_path: Path) -> None:
    manifest_path, served = _fixture(tmp_path)
    manifest = installer.load_manifest(manifest_path)
    manifest["tools"]["fb"]["own_prefix"] = "fb-test-2.0"

    def fetch(url: str, dest: Path) -> None:
        dest.write_bytes(served["fb"])

    prefix = tmp_path / "p"
    assert installer.install(manifest, ["fb"], "x86_64", prefix, fetch) == ["fb 2.0: fake 2.0"]
    assert sorted(p.name for p in prefix.iterdir()) == ["fb-test-2.0"]
    assert (prefix / "fb-test-2.0" / "fb").is_file()
    for bad in ("../x", "a/b", "/abs", ".."):
        with pytest.raises(installer.ToolchainError, match="one plain directory"):
            installer.tool_prefix({"own_prefix": bad}, prefix)


def test_drift_when_a_test_binary_would_shadow_the_pin_on_path(tree: Path) -> None:
    manifest = tree / "scripts/toolchain.toml"
    _edit(manifest, 'own_prefix = "bd-test-1.4.2"\n', "")
    errors = drift.check(tree)
    assert any("'bd' is installed by bd, bd-test" in e for e in errors), errors
    _edit(manifest, "[tools.bd-test]\n", '[tools.bd-test]\nown_prefix = "a/b"\n')
    assert any("own_prefix must be one plain directory name" in e for e in drift.check(tree))


def test_drift_when_the_bd_test_hash_or_version_leaves_the_flakes_latest_pin(tree: Path) -> None:
    """bh-qnsuoj: [tools.bd-test] is checked against flake.nix's `latest` bd, not left unchecked."""
    assert drift.check(tree) == []
    manifest = tree / "scripts" / "toolchain.toml"
    text = manifest.read_text(encoding="utf-8")
    good = "14b7d8edd3c45a1799f45bdfdfcf1a57dd85a83ec05432d9bcc8f4eb434d676b"
    _edit(manifest, good, "0" * 64)
    assert any("bd-test linux-x86_64" in e and "beads-latest" in e for e in drift.check(tree))
    manifest.write_text(text, encoding="utf-8")
    head = 'version = "1.4.2"\nkind = "archive"\ndefault = false'
    _edit(manifest, head, head.replace("1.4.2", "1.4.3"))
    assert any("beads-latest is '1.4.2'" in e for e in drift.check(tree))
