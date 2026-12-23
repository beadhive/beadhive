"""The validator's git: built on main once, restored read-only by every validate job (bh-atzrge).

``.github/actions/validate-setup/git_prebuilt.py`` restores the build of the main-only producer
``.github/workflows/validate-git.yml`` instead of compiling git on every job, and falls back to
the from-source build on any miss or doubt.  The proof cannot be a GitHub run, so this pins the
shape offline: a fake GitHub REST API (no network), a fake git tree (shell scripts that print a
version), a fake library probe (no ldd), and the action's step run as written against stand-ins.
Every token below is a planted dummy.
"""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

import pytest
import yaml

from beadhive.modules.work.domain.validator_digest import VALIDATOR_TOOLING_PATHS

ROOT = Path(__file__).resolve().parents[1]
ACTION_DIR = ROOT / ".github" / "actions" / "validate-setup"
PRODUCER = ROOT / ".github" / "workflows" / "validate-git.yml"
DISPATCH = ROOT / ".github" / "workflows" / "validate-dispatch.yml"

pytestmark = pytest.mark.reads_repo(
    paths=[
        ".github/actions/validate-setup/**",
        ".github/workflows/validate-git.yml",
        ".github/workflows/validate-dispatch.yml",
        "scripts/toolchain.toml",
    ]
)


def _load():
    """Import the helper from the action directory without leaving a __pycache__ in it."""
    spec = importlib.util.spec_from_file_location("git_prebuilt", ACTION_DIR / "git_prebuilt.py")
    module = importlib.util.module_from_spec(spec)
    previous, sys.dont_write_bytecode = sys.dont_write_bytecode, True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = previous
    return module


gp = _load()

VERSION = "2.55.0"
REPO = "beadhive/beadhive"
API = "https://api.example.test"
TOKEN = "planted-dummy-token"  # a planted dummy, never a real credential
TOOL = {
    "version": VERSION,
    "kind": "git-source",
    "make_flags": ["NO_TCLTK=1", "NO_RUST=YesPlease"],
    "apt_build_deps": ["gcc"],
    "platforms": {"any": {"url": "https://example.test/git-2.55.0.tar.xz", "sha256": "0" * 64}},
}
LOGICAL_ROOT = Path("/opt/bh-validate/git")
KEY = gp.git_key(TOOL, LOGICAL_ROOT, b"installer", b"producer", "ubuntu24", "x86_64")
ENV = {
    gp.TOKEN_ENV: TOKEN,
    "GITHUB_REPOSITORY": REPO,
    "GITHUB_API_URL": API,
    "ImageOS": "ubuntu24",
    "ImageVersion": "20261214.1",
}


def _no_libs(_path: Path) -> str:
    return "\tlibc.so.6 => /lib/x86_64-linux-gnu/libc.so.6\n"


def _fake_git(root: Path, version: str = VERSION) -> Path:
    for name in gp.REQUIRED_FILES:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f'#!/bin/sh\necho "git version {version}"\n', encoding="utf-8")
        path.chmod(0o755)
    (root / "share" / "git-core" / "templates").mkdir(parents=True)
    os.link(root / "bin" / "git", root / "libexec" / "git-core" / "git-status")  # a builtin
    return root


def _pack(tmp_path: Path, version: str = VERSION) -> Path:
    built = _fake_git(tmp_path / "built", version)
    out = tmp_path / "out"
    gp.pack(TOOL | {"version": version}, built, KEY, out, ENV, libs=_no_libs)
    return out


def _zip(members: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, data in members.items():
            archive.writestr(name, data)
    return buffer.getvalue()


def _zip_of(out: Path) -> bytes:
    return _zip({p.name: p.read_bytes() for p in sorted(out.iterdir())})


def _run(run_id: int = 7, **over) -> dict:
    run = {
        "id": run_id,
        "path": gp.PRODUCER_PATH,
        "head_branch": "main",
        "head_sha": "a" * 40,
        "event": "push",
        "status": "completed",
        "conclusion": "success",
        "repository": {"id": 11, "full_name": REPO},
        "head_repository": {"id": 11, "full_name": REPO},
    }
    return run | over


def _artifact(run_id: int = 7, blob: bytes = b"", **over) -> dict:
    artifact = {
        "id": 900 + run_id,
        "name": KEY,
        "expired": False,
        "size_in_bytes": max(len(blob), 1),
        "digest": f"sha256:{hashlib.sha256(blob).hexdigest()}",
        "workflow_run": {
            "id": run_id,
            "head_branch": "main",
            "repository_id": 11,
            "head_repository_id": 11,
        },
    }
    return artifact | over


class FakeApi:
    """GitHub's REST API as a dict; records every call and the token it carried."""

    def __init__(self, runs: list[dict], artifacts: dict[int, list[dict]], blobs: dict[int, bytes]):
        self.runs, self.artifacts, self.blobs = runs, artifacts, blobs
        self.calls: list[tuple[str, str | None]] = []
        self.fail: int | None = None

    def __call__(self, url: str, token: str | None):
        self.calls.append((url, token))
        if self.fail is not None:
            raise urllib.error.HTTPError(url, self.fail, "planted", {}, None)
        base = f"{API}/repos/{REPO}/actions"
        headers = {"X-RateLimit-Remaining": "999"}
        if url.startswith(f"{base}/workflows/validate-git.yml/runs?"):
            assert "branch=main" in url and "status=success" in url
            return json.dumps({"workflow_runs": self.runs}).encode(), headers
        for run_id, listing in self.artifacts.items():
            if url.startswith(f"{base}/runs/{run_id}/artifacts?"):
                assert f"name={KEY}" in url
                return json.dumps({"artifacts": listing}).encode(), headers
        for artifact_id, blob in self.blobs.items():
            if url == f"{base}/artifacts/{artifact_id}/zip":
                return blob, {}
        raise AssertionError(f"unexpected GET {url}")


def _api_for(blob: bytes, *, run: dict | None = None, artifact: dict | None = None) -> FakeApi:
    run = run or _run()
    artifact = artifact or _artifact(run["id"], blob)
    return FakeApi([run], {run["id"]: [artifact]}, {artifact["id"]: blob})


def _restore(tmp_path: Path, api, env=ENV, libs=_no_libs) -> tuple[Path, str]:
    root = tmp_path / "restored"
    return root, gp.restore(TOOL, root, KEY, env, http=api, libs=libs)


# ---- the key ----------------------------------------------------------------------------------


def test_the_key_names_version_image_and_arch_and_digests_the_whole_recipe():
    assert KEY.startswith("bh-git-2.55.0-ubuntu24-x86_64-")
    assert len(KEY.rsplit("-", 1)[1]) == 16
    same = gp.git_key(dict(TOOL), LOGICAL_ROOT, b"installer", b"producer", "ubuntu24", "x86_64")
    assert same == KEY
    variants = [
        (TOOL | {"make_flags": ["NO_TCLTK=1"]}, LOGICAL_ROOT, b"installer", b"producer"),
        (TOOL | {"apt_build_deps": ["gcc", "make"]}, LOGICAL_ROOT, b"installer", b"producer"),
        (
            TOOL | {"platforms": {"any": {"sha256": "1" * 64}}},
            LOGICAL_ROOT,
            b"installer",
            b"producer",
        ),
        (TOOL, Path("/opt/elsewhere"), b"installer", b"producer"),
        (TOOL, LOGICAL_ROOT, b"another installer", b"producer"),
        (TOOL, LOGICAL_ROOT, b"installer", b"another producer"),
    ]
    keys = {gp.git_key(t, r, i, p, "ubuntu24", "x86_64") for t, r, i, p in variants}
    assert KEY not in keys and len(keys) == len(variants)
    assert gp.git_key(TOOL, LOGICAL_ROOT, b"installer", b"producer", "ubuntu22", "x86_64") != KEY
    assert gp.git_key(TOOL, LOGICAL_ROOT, b"installer", b"producer", "ubuntu24", "aarch64") != KEY


@pytest.mark.parametrize("value", ["", "Ubuntu24", "ubuntu 24", "../x", "a" * 33])
def test_no_runner_image_means_no_key(value):
    with pytest.raises(gp.Unavailable):
        gp.image_os({"ImageOS": value} if value else {})


# ---- restore: the happy path ------------------------------------------------------------------


def test_a_main_built_pack_restores_read_only_and_verified(tmp_path):
    blob = _zip_of(_pack(tmp_path))
    api = _api_for(blob)
    root, line = _restore(tmp_path, api)
    assert "git version 2.55.0" in line and "producer run 7" in line and "main at aaaa" in line
    assert "20261214.1" in line  # both images are logged
    for name in gp.REQUIRED_FILES:
        assert (root / name).is_file()
    builtin = root / "libexec" / "git-core" / "git-status"
    assert builtin.stat().st_ino == (root / "bin" / "git").stat().st_ino  # hardlinks survive
    # Three calls, each to the API with the job token: the runs, the run's artifacts, the zip.
    assert len(api.calls) == 3 and all(token == TOKEN for _, token in api.calls)
    assert all(url.startswith(f"{API}/repos/{REPO}/actions/") for url, _ in api.calls)


def test_a_pack_without_a_github_digest_is_still_checked_by_its_manifest(tmp_path):
    blob = _zip_of(_pack(tmp_path))
    artifact = _artifact(7, blob)
    del artifact["digest"]
    root, _ = _restore(tmp_path, _api_for(blob, artifact=artifact))
    assert (root / "bin" / "git").is_file()


def test_the_newest_trusted_run_with_the_key_wins_and_untrusted_runs_are_never_asked(tmp_path):
    blob = _zip_of(_pack(tmp_path))
    untrusted = [
        _run(1, path=".github/workflows/validate-dispatch.yml"),  # a candidate job's own run
        _run(2, head_branch="bh/validate/x"),
        _run(3, event="pull_request_target"),
        _run(4, event="workflow_run"),
        _run(5, conclusion="failure"),
        _run(6, head_repository={"id": 99, "full_name": "fork/beadhive"}),
        _run(8, repository={"id": 11, "full_name": "someone/else"}),
        "not a run",
    ]
    good = _run(9)
    api = FakeApi(untrusted + [good], {9: [_artifact(9, blob)]}, {909: blob})
    _restore(tmp_path, api)
    asked = [url for url, _ in api.calls if "/artifacts?" in url]
    assert asked and all("/runs/9/" in url for url in asked)


def test_at_most_a_few_trusted_runs_are_examined(tmp_path):
    runs = [_run(i) for i in range(1, 10)]
    api = FakeApi(runs, {i: [] for i in range(1, 10)}, {})
    with pytest.raises(gp.Unavailable, match="no artifact"):
        _restore(tmp_path, api)
    assert len([u for u, _ in api.calls if "/artifacts?" in u]) == gp.RUNS_EXAMINED


# ---- restore: everything that falls back to the source build ----------------------------------


@pytest.mark.parametrize(
    "change",
    [
        {"name": "bh-git-2.55.0-ubuntu24-x86_64-0000000000000000"},
        {"expired": True},
        {"size_in_bytes": 0},
        {"size_in_bytes": 512 * 1024 * 1024},
        {"workflow_run": {"id": 1234, "head_branch": "main", "repository_id": 11}},
        {"workflow_run": {"id": 7, "head_branch": "x", "repository_id": 11}},
        {"workflow_run": {"id": 7, "head_branch": "main", "repository_id": 12}},
    ],
)
def test_an_artifact_that_is_not_the_runs_own_under_the_key_is_refused(tmp_path, change):
    blob = _zip_of(_pack(tmp_path))
    api = _api_for(blob, artifact=_artifact(7, blob) | change)
    with pytest.raises(gp.Unavailable, match="no artifact"):
        _restore(tmp_path, api)
    assert not [url for url, _ in api.calls if url.endswith("/zip")]


def test_a_zip_that_differs_from_githubs_digest_is_refused(tmp_path):
    blob = _zip_of(_pack(tmp_path))
    artifact = _artifact(7, blob) | {"digest": "sha256:" + "f" * 64}
    with pytest.raises(gp.Unavailable, match="digest"):
        _restore(tmp_path, _api_for(blob, artifact=artifact))
    assert not (tmp_path / "restored").exists()


def _repacked(out: Path, **manifest_change) -> bytes:
    manifest = json.loads((out / gp.MANIFEST).read_text()) | manifest_change
    return _zip(
        {gp.MANIFEST: json.dumps(manifest).encode(), gp.TARBALL: (out / gp.TARBALL).read_bytes()}
    )


@pytest.mark.parametrize(
    "change",
    [
        {"key": "bh-git-2.55.0-ubuntu24-x86_64-ffffffffffffffff"},
        {"version": "2.54.0"},
        {"sha256": "0" * 64},
        {"format": 2},
    ],
)
def test_a_manifest_that_does_not_match_the_key_version_or_tarball_is_refused(tmp_path, change):
    blob = _repacked(_pack(tmp_path), **change)
    with pytest.raises(gp.Unavailable, match="manifest"):
        _restore(tmp_path, _api_for(blob))
    assert not (tmp_path / "restored").exists()


def test_a_zip_with_anything_else_in_it_is_refused(tmp_path):
    out = _pack(tmp_path)
    (out / "extra.sh").write_text("planted\n")
    with pytest.raises(gp.Unavailable, match="holds"):
        _restore(tmp_path, _api_for(_zip_of(out)))


def test_a_tarball_that_escapes_the_root_is_refused_and_leaves_nothing(tmp_path):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        data = b"planted\n"
        info = tarfile.TarInfo("../escaped")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    tarball = buffer.getvalue()
    manifest = {
        "format": gp.PACK_FORMAT,
        "key": KEY,
        "version": VERSION,
        "sha256": hashlib.sha256(tarball).hexdigest(),
    }
    blob = _zip({gp.MANIFEST: json.dumps(manifest).encode(), gp.TARBALL: tarball})
    with pytest.raises(gp.Unavailable, match="did not unpack"):
        _restore(tmp_path, _api_for(blob))
    assert not (tmp_path / "escaped").exists() and not (tmp_path / "restored").exists()


def test_a_restored_git_of_another_version_is_removed_again(tmp_path):
    # A pack whose manifest says 2.55.0 but whose git prints another version.
    built = _fake_git(tmp_path / "built", "2.54.0")
    out = tmp_path / "out"
    out.mkdir()
    with tarfile.open(out / gp.TARBALL, "w:gz") as tar:
        for child in sorted(built.iterdir()):
            tar.add(child, arcname=child.name)
    tarball = (out / gp.TARBALL).read_bytes()
    manifest = {
        "format": gp.PACK_FORMAT,
        "key": KEY,
        "version": VERSION,
        "sha256": hashlib.sha256(tarball).hexdigest(),
    }
    blob = _zip({gp.MANIFEST: json.dumps(manifest).encode(), gp.TARBALL: tarball})
    with pytest.raises(gp.Unavailable, match="not git 2.55.0"):
        _restore(tmp_path, _api_for(blob))
    assert not (tmp_path / "restored").exists()


def test_an_unresolved_shared_library_is_refused(tmp_path):
    blob = _zip_of(_pack(tmp_path))
    with pytest.raises(gp.Unavailable, match="shared library"):
        _restore(tmp_path, _api_for(blob), libs=lambda _p: "\tlibcurl.so.4 => not found\n")
    assert not (tmp_path / "restored").exists()


@pytest.mark.parametrize("status", [403, 404, 429, 500])
def test_an_api_error_falls_back(tmp_path, status):
    api = _api_for(b"")
    api.fail = status
    with pytest.raises(gp.Unavailable, match=f"HTTP {status}"):
        _restore(tmp_path, api)


@pytest.mark.parametrize(
    "env",
    [
        {k: v for k, v in ENV.items() if k != gp.TOKEN_ENV},
        ENV | {gp.TOKEN_ENV: ""},
        ENV | {"GITHUB_REPOSITORY": ""},
        ENV | {"GITHUB_REPOSITORY": "no-slash"},
        ENV | {"GITHUB_API_URL": "http://api.example.test"},
    ],
)
def test_no_lookup_without_a_token_a_repository_or_https(tmp_path, env):
    api = _api_for(b"")
    with pytest.raises(gp.Unavailable):
        _restore(tmp_path, api, env=env)
    assert api.calls == []


def test_a_root_that_already_holds_files_is_never_written(tmp_path):
    root = tmp_path / "restored"
    root.mkdir()
    (root / "keep").write_text("x")
    api = _api_for(b"")
    with pytest.raises(gp.Unavailable, match="not empty"):
        gp.restore(TOOL, root, KEY, ENV, http=api, libs=_no_libs)
    assert api.calls == [] and (root / "keep").read_text() == "x"


# ---- the token goes to the API host only ------------------------------------------------------


def test_the_token_is_never_forwarded_to_the_storage_host_a_zip_redirects_to(monkeypatch):
    seen = []

    class Response(io.BytesIO):
        headers = {}

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def urlopen(request, timeout):
        seen.append(request)
        return Response(b"{}")

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    gp.http_get(f"{API}/repos/{REPO}/actions/artifacts/1/zip", TOKEN)
    (request,) = seen
    assert request.unredirected_hdrs == {"Authorization": f"Bearer {TOKEN}"}
    assert "Authorization" not in request.headers
    redirected = urllib.request.HTTPRedirectHandler().redirect_request(
        request, None, 302, "Found", {}, "https://storage.example.test/blob?sig=x"
    )
    assert redirected.get_header("Authorization") is None


# ---- the CLI ----------------------------------------------------------------------------------


def _cli_files(tmp_path: Path) -> list[str]:
    manifest = tmp_path / "toolchain.toml"
    manifest.write_text(
        '[tools.git]\nversion = "2.55.0"\nkind = "git-source"\n'
        'make_flags = ["NO_RUST=YesPlease"]\n',
        encoding="utf-8",
    )
    (tmp_path / "install_toolchain.py").write_text("# planted installer\n", encoding="utf-8")
    producer = tmp_path / "validate-git.yml"
    producer.write_text("# planted producer\n", encoding="utf-8")
    return ["--manifest", str(manifest), "--producer", str(producer), "--arch", "x86_64"]


def test_the_cli_key_needs_a_runner_image(tmp_path, capsys):
    args = _cli_files(tmp_path) + ["--root", str(tmp_path / "git")]
    assert gp.main([*args, "key"], env={"ImageOS": "ubuntu24"}) == 0
    assert capsys.readouterr().out.startswith("bh-git-2.55.0-ubuntu24-x86_64-")
    assert gp.main([*args, "key"], env={}) == 1


def test_the_cli_restore_fails_soft_and_never_prints_the_token(tmp_path, capsys):
    def refused(url, token):
        raise urllib.error.HTTPError(url, 403, "Resource not accessible by integration", {}, None)

    args = _cli_files(tmp_path) + ["--root", str(tmp_path / "git")]
    assert gp.main([*args, "restore"], env=ENV, http=refused, libs=_no_libs) == 1
    captured = capsys.readouterr()
    assert "HTTP 403" in captured.err and TOKEN not in captured.out + captured.err


def test_the_cli_check_asserts_the_exact_version(tmp_path, capsys):
    args = _cli_files(tmp_path)
    good = _fake_git(tmp_path / "good")
    assert gp.main([*args, "--root", str(good), "check"], env={}, libs=_no_libs) == 0
    assert capsys.readouterr().out.strip() == "git version 2.55.0"
    bad = _fake_git(tmp_path / "bad", "2.55.01")
    assert gp.main([*args, "--root", str(bad), "check"], env={}, libs=_no_libs) == 1


def test_the_cli_pack_prints_the_key_it_packed_under(tmp_path, capsys):
    args = _cli_files(tmp_path)
    built = _fake_git(tmp_path / "built")
    out = tmp_path / "out"
    env = {"ImageOS": "ubuntu24", "ImageVersion": "20261214.1"}
    assert (
        gp.main([*args, "--root", str(built), "pack", "--out", str(out)], env=env, libs=_no_libs)
        == 0
    )
    key = capsys.readouterr().out.strip()
    manifest = json.loads((out / gp.MANIFEST).read_text())
    assert manifest["key"] == key and manifest["image_version"] == "20261214.1"
    assert manifest["sha256"] == hashlib.sha256((out / gp.TARBALL).read_bytes()).hexdigest()
    with tarfile.open(out / gp.TARBALL) as tar:
        assert {m.uid for m in tar.getmembers()} == {0} and "bin/git" in tar.getnames()


# ---- the setup action's git step, run as written ----------------------------------------------


def _git_step() -> dict:
    steps = yaml.safe_load((ACTION_DIR / "action.yml").read_text(encoding="utf-8"))["runs"]["steps"]
    return next(s for s in steps if str(s.get("name", "")).startswith("git, the pinned version"))


def _run_git_step(tmp_path: Path, restore_rc: int) -> tuple[subprocess.CompletedProcess, list]:
    step = _git_step()
    tooling = tmp_path / "tooling"
    (tooling / "scripts").mkdir(parents=True)
    (tooling / ".github" / "actions" / "validate-setup").mkdir(parents=True)
    log = tmp_path / "calls.jsonl"
    record = (
        "import json, os, sys\n"
        f"open({str(log)!r}, 'a').write(json.dumps([os.path.basename(sys.argv[0]), sys.argv[1:],"
        f" os.environ.get('BH_GIT_PREBUILT_TOKEN')]) + '\\n')\n"
    )
    (tooling / "scripts" / "install_toolchain.py").write_text(record, encoding="utf-8")
    (tooling / ".github" / "actions" / "validate-setup" / "git_prebuilt.py").write_text(
        record + f"sys.exit({restore_rc} if sys.argv[-1] == 'restore' else 0)\n", encoding="utf-8"
    )
    root = tmp_path / "opt-git"
    script = step["run"].replace("/opt/bh-validate/git", str(root))  # never the host's /opt
    assert str(root) in script
    env = {"PATH": os.environ["PATH"], "TOOLING": str(tooling), "BH_GIT_PREBUILT_TOKEN": TOKEN}
    assert set(step["env"]) == set(env) - {"PATH"}
    done = subprocess.run(
        ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", script],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    calls = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    return done, calls


def test_the_git_step_restores_then_asserts_and_builds_nothing(tmp_path):
    done, calls = _run_git_step(tmp_path, 0)
    assert done.returncode == 0, done.stderr
    assert [(name, argv[-1]) for name, argv, _ in calls] == [
        ("git_prebuilt.py", "restore"),
        ("git_prebuilt.py", "check"),
    ]
    assert "restored from the main-built artifact" in done.stdout


def test_the_git_step_builds_from_source_on_a_miss_without_the_token(tmp_path):
    done, calls = _run_git_step(tmp_path, 1)
    assert done.returncode == 0, done.stderr
    names = [name for name, _, _ in calls]
    assert names == ["git_prebuilt.py", "install_toolchain.py", "git_prebuilt.py"]
    _, argv, token = calls[1]
    assert argv == ["--prefix", str(tmp_path / "opt-git" / "bin"), "--tool", "git"]
    assert token == ""  # the source build never holds the job token
    assert calls[2][1][-1] == "check"
    assert "::notice title=validate-setup::" in done.stdout


def test_the_git_step_reads_the_validators_own_files_with_the_job_token_only():
    step = _git_step()
    assert step["if"] == "${{ inputs.profile != 'collect' }}"
    assert step["env"] == {
        "TOOLING": "${{ inputs.tooling }}",
        "BH_GIT_PREBUILT_TOKEN": "${{ github.token }}",
    }
    run = step["run"]
    assert '"$TOOLING/.github/actions/validate-setup/git_prebuilt.py"' in run
    assert '--manifest "$TOOLING/scripts/toolchain.toml"' in run
    assert "python3 -I " in run and "${{" not in run
    steps = yaml.safe_load((ACTION_DIR / "action.yml").read_text(encoding="utf-8"))["runs"]["steps"]
    names = [str(s.get("name", "")) for s in steps]
    git = names.index(step["name"])
    # Before any candidate code: the fence and the candidate's uv sync come after it.
    assert git < next(i for i, n in enumerate(names) if n.startswith("enable the fence"))
    assert git < next(i for i, n in enumerate(names) if n.startswith("uv sync"))
    root = next(s for s in steps if str(s.get("name", "")).startswith("pinned toolchain root"))
    assert 'echo /opt/bh-validate/git/bin >>"$GITHUB_PATH"' in root["run"]


# ---- the producer: main only, main's own tree, read-only --------------------------------------


def _producer() -> dict:
    return yaml.safe_load(PRODUCER.read_text(encoding="utf-8"))


def test_the_producer_runs_on_main_only_from_trusted_events_with_no_input():
    document = _producer()
    triggers = document.get("on", document.get(True))
    assert set(triggers) == gp.PRODUCER_EVENTS
    assert triggers["workflow_dispatch"] in (None, {})  # no input of any kind
    assert triggers["push"]["branches"] == ["main"]
    assert document["permissions"] == {"contents": "read"}
    (job,) = document["jobs"].values()
    assert job["if"] == "${{ github.ref == 'refs/heads/main' }}"
    assert "permissions" not in job and job["runs-on"] == "ubuntu-24.04"
    text = PRODUCER.read_text(encoding="utf-8")
    assert not re.search(r"\$\{\{\s*secrets\b", text) and "actions/cache" not in text


def test_the_producer_rebuilds_whenever_an_input_of_the_key_changes():
    paths = set(_producer().get("on", _producer().get(True))["push"]["paths"])
    assert paths == {
        "scripts/toolchain.toml",
        "scripts/install_toolchain.py",
        ".github/actions/validate-setup/git_prebuilt.py",
        gp.PRODUCER_PATH,
    }


def test_the_producer_builds_mains_own_tree_into_the_roots_the_setup_restores():
    (job,) = _producer()["jobs"].values()
    checkouts = [s for s in job["steps"] if str(s.get("uses", "")).startswith("actions/checkout@")]
    assert len(checkouts) == 1
    assert checkouts[0]["with"] == {"ref": "${{ github.sha }}", "persist-credentials": False}
    for step in job["steps"]:
        if "uses" in step:
            assert "@" in step["uses"] and len(step["uses"].split("@")[1].split()[0]) == 40
        assert "${{" not in step.get("run", "")
    build = next(s for s in job["steps"] if s.get("id") == "build")["run"]
    assert (
        "root=/opt/bh-validate/git" in build and "root=/opt/bh-validate/git" in _git_step()["run"]
    )
    assert 'install_toolchain.py --prefix "$root/bin" --tool git' in build
    assert 'pack --out "$out"' in build
    upload = next(s for s in job["steps"] if "upload-artifact@" in str(s.get("uses", "")))
    assert upload["with"]["name"] == "${{ steps.build.outputs.key }}"
    assert upload["with"]["if-no-files-found"] == "error"


def test_the_producer_and_the_helper_are_in_the_validator_path_set():
    assert gp.PRODUCER_PATH == str(PRODUCER.relative_to(ROOT))
    assert gp.PRODUCER_PATH in VALIDATOR_TOOLING_PATHS
    assert ".github/actions/validate-setup/" in VALIDATOR_TOOLING_PATHS  # the helper's directory
    assert gp.DEFAULT_PRODUCER == PRODUCER


def test_the_manifest_carries_the_make_flags_the_key_digests():
    import tomllib

    tool = tomllib.loads((ROOT / "scripts" / "toolchain.toml").read_text())["tools"]["git"]
    assert tool["version"] == VERSION  # oracle-corpus parity
    assert "NO_RUST=YesPlease" in tool["make_flags"]
    assert not [f for f in tool["make_flags"] if f.startswith("prefix=")]


def test_only_the_setup_jobs_that_install_git_read_actions():
    jobs = yaml.safe_load(DISPATCH.read_text(encoding="utf-8"))["jobs"]
    readers = {n for n, j in jobs.items() if (j.get("permissions") or {}).get("actions") == "read"}
    assert readers == {"shard", "shard-unfenced", "leg"}
