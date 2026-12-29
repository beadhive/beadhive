from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest

# Every test plants a release checkout from the checkout's own release scripts.
pytestmark = pytest.mark.reads_repo(
    paths=["scripts/**", "server.json", "src/beadhive/modules/work/adapters/tracked_edits.py"]
)

ROOT = Path(__file__).resolve().parents[1]
TRANSACTION_SCRIPTS = (
    "next-version.sh",
    "prepare-release-version.sh",
    "sync-mcp-version.py",
    "release_transaction.py",
)


def _git(repo: Path, *args: str, input_text: str | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=repo,
        input=input_text,
        capture_output=True,
        text=True,
        check=False,
    )


def _must_git(repo: Path, *args: str) -> str:
    result = _git(repo, *args)
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


@dataclass
class ReleaseRepo:
    root: Path
    environment: dict[str, str]
    start: str
    key: Path
    binary: Path

    def transaction(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "scripts/release_transaction.py", *args],
            cwd=self.root,
            env=self.environment,
            capture_output=True,
            text=True,
            check=False,
        )


def _release_repo(tmp_path: Path, *, generator_fails: bool = False) -> ReleaseRepo:
    repo = tmp_path / "repo"
    scripts = repo / "scripts"
    binary = tmp_path / "bin"
    scripts.mkdir(parents=True)
    binary.mkdir()
    for name in TRANSACTION_SCRIPTS:
        shutil.copy2(ROOT / "scripts" / name, scripts / name)
    if generator_fails:
        prepare = scripts / "prepare-release-version.sh"
        prepare.write_text(prepare.read_text() + "exit 42\n")

    edits = "src/beadhive/modules/work/adapters/tracked_edits.py"
    (repo / edits).parent.mkdir(parents=True)
    shutil.copy2(ROOT / edits, repo / edits)

    key = tmp_path / "release-key"
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True)
    public = key.with_suffix(".pub").read_text().strip()
    allowed = tmp_path / "allowed_signers"
    allowed.write_text(f"release@example.com {public}\n")

    pyproject = repo / "pyproject.toml"
    pyproject.write_text(
        """[project]
name = "release-fixture"
version = "0.16.1"

[tool.commitizen]
name = "cz_conventional_commits"
version_provider = "pep621"
version_scheme = "pep440"
tag_format = "v$version"
annotated_tag = true
pre_bump_hooks = ["scripts/prepare-release-version.sh $CZ_PRE_NEW_VERSION"]
"""
    )
    shutil.copy2(ROOT / "server.json", repo / "server.json")
    subprocess.run([sys.executable, str(scripts / "sync-mcp-version.py")], check=True)
    (repo / "uv.lock").write_text('version = "0.16.1"\n')
    (repo / "CHANGELOG.md").write_text("# Changelog\n")
    uv = binary / "uv"
    uv.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = run ] && [ "$2" = --no-sync ] && [ "$3" = python ]; '
        'then shift 3; exec python3 "$@"; fi\n'
        'test "$1" = version && test "$2" = --no-sync || exit 64\n'
        "python3 - \"$3\" <<'PY'\n"
        "from pathlib import Path\n"
        "import sys\n"
        "version = sys.argv[1]\n"
        "for name in ('pyproject.toml', 'uv.lock'):\n"
        "    path = Path(name)\n"
        "    path.write_text(path.read_text().replace('0.16.1', version))\n"
        "PY\n"
    )
    uv.chmod(0o755)
    bh = binary / "bh"
    bh.write_text('#!/bin/sh\nprintf \'%s\\n\' "$*" >> "$BH_LOG"\nexit ${BH_RC:-0}\n')
    bh.chmod(0o755)
    (binary / "python3").symlink_to(sys.executable)

    _must_git(repo, "init", "-q", "-b", "main")
    for key_name, value in (
        ("user.name", "Release Test"),
        ("user.email", "release@example.com"),
        ("gpg.format", "ssh"),
        ("user.signingkey", str(key.with_suffix(".pub"))),
        ("gpg.ssh.allowedSignersFile", str(allowed)),
        ("commit.gpgsign", "true"),
        ("tag.gpgsign", "false"),
    ):
        _must_git(repo, "config", key_name, value)
    _must_git(repo, "add", "-A")
    _must_git(repo, "commit", "-qm", "chore: seed release fixture")
    _must_git(repo, "tag", "-a", "v0.16.1", "-m", "v0.16.1")
    (repo / "change.txt").write_text("fix\n")
    _must_git(repo, "add", "change.txt")
    _must_git(repo, "commit", "-qm", "fix: prepare patch release")
    start = _must_git(repo, "rev-parse", "HEAD")

    changelog_tool = Path(sys.executable).with_name("cz")
    assert changelog_tool.is_file()
    environment = {
        **os.environ,
        "PATH": f"{binary}:{os.environ['PATH']}",
        "BH_EXEC": str(bh),
        "BH_LOG": str(tmp_path / "bh.log"),
        "CZ_EXEC": str(changelog_tool),
        "UV_EXEC": str(uv),
    }
    return ReleaseRepo(repo, environment, start, key, binary)


def _signing_fingerprint(release_repo: ReleaseRepo) -> str:
    result = subprocess.run(
        ["ssh-keygen", "-lf", str(release_repo.key.with_suffix(".pub")), "-E", "sha256"],
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.split()[1]


def _install_git_wrapper(
    release_repo: ReleaseRepo,
    *,
    verify_exit: int = 1,
    delete_exit: int | None = None,
    reset_noop: bool = False,
) -> None:
    real_git = shutil.which("git")
    assert real_git is not None
    wrapper = release_repo.binary / "git"
    fingerprint = _signing_fingerprint(release_repo)
    signature_line = f'Good "git" signature for release@example.com with ED25519 key {fingerprint}'
    wrapper.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = verify-tag ]; then\n'
        f"  echo '{signature_line}' >&2\n"
        '  echo "No principal matched." >&2\n'
        f"  exit {verify_exit}\n"
        "fi\n"
        + (
            f'if [ "$1" = update-ref ] && [ "$2" = -d ]; then\n  exit {delete_exit}\nfi\n'
            if delete_exit is not None
            else ""
        )
        + ('if [ "$1" = reset ] && [ "$2" = --hard ]; then exit 0; fi\n' if reset_noop else "")
        + f'exec "{real_git}" "$@"\n'
    )
    wrapper.chmod(0o755)


@pytest.mark.integration
def test_bump_creates_one_exact_signed_commit_and_tag_without_generated_artifact_churn(
    tmp_path: Path,
) -> None:
    release_repo = _release_repo(tmp_path)

    result = release_repo.transaction("bump", "0.16.2")

    assert result.returncode == 0, result.stderr
    head = _must_git(release_repo.root, "rev-parse", "HEAD")
    assert _must_git(release_repo.root, "show", "-s", "--format=%P", head) == release_repo.start
    assert set(
        _must_git(
            release_repo.root, "diff-tree", "--no-commit-id", "--name-only", "-r", head
        ).splitlines()
    ) == {
        "CHANGELOG.md",
        "pyproject.toml",
        "uv.lock",
        "server.json",
    }
    metadata = json.loads((release_repo.root / "server.json").read_text())
    assert metadata["version"] == metadata["packages"][0]["version"] == "0.16.2"
    client = metadata["_meta"]["io.modelcontextprotocol.registry/publisher-provided"]
    assert client["clientConfiguration"]["mcpServers"]["bh"] == {"command": "bh-mcp", "args": []}
    assert client["uvxClientConfiguration"]["mcpServers"]["bh"]["args"] == [
        "--from",
        "release-fixture==0.16.2",
        "bh-mcp",
    ]
    assert _must_git(release_repo.root, "cat-file", "-t", "v0.16.2") == "tag"
    assert _must_git(release_repo.root, "rev-parse", "v0.16.2^{commit}") == head
    assert release_repo.transaction("verify", "0.16.2", "--tag", "v0.16.2").returncode == 0
    assert (tmp_path / "bh.log").read_text().splitlines() == ["release preflight"]


@pytest.mark.integration
def test_explicit_gate_override_is_forwarded_to_preflight(tmp_path: Path) -> None:
    release_repo = _release_repo(tmp_path)

    result = release_repo.transaction("bump", "0.16.2", "--gate", "just custom-gate")

    assert result.returncode == 0, result.stderr
    assert (tmp_path / "bh.log").read_text().splitlines() == [
        "release preflight --gate just custom-gate"
    ]


def test_skipped_exact_version_refuses_before_mutation(tmp_path: Path) -> None:
    release_repo = _release_repo(tmp_path)

    result = release_repo.transaction("bump", "0.16.3")

    assert result.returncode == 1
    assert "not an allowed successor of '0.16.1'" in result.stderr
    assert "0.16.2" in result.stderr
    assert _must_git(release_repo.root, "rev-parse", "HEAD") == release_repo.start
    assert _must_git(release_repo.root, "status", "--porcelain") == ""
    assert _must_git(release_repo.root, "tag", "--list", "v0.16.3") == ""


def test_a_dirty_tree_refuses_the_bump_before_the_preflight_runs(tmp_path: Path) -> None:
    """The clean-tree check comes first, whatever the preflight would answer (bh-er64ua: the
    host's ``release.preflight_defers_to_push`` relaxes only R's release proof, nothing here)."""
    release_repo = _release_repo(tmp_path)
    (release_repo.root / "change.txt").write_text("uncommitted\n")

    result = release_repo.transaction("bump", "0.16.2")

    assert result.returncode == 1
    assert "release bump requires a clean working tree" in result.stderr
    assert not (tmp_path / "bh.log").exists()  # `bh release preflight` never ran
    assert _must_git(release_repo.root, "rev-parse", "HEAD") == release_repo.start
    assert _must_git(release_repo.root, "tag", "--list", "v0.16.2") == ""


def test_generator_failure_rolls_back_files_commit_and_tag(tmp_path: Path) -> None:
    release_repo = _release_repo(tmp_path, generator_fails=True)

    result = release_repo.transaction("bump", "0.16.2")

    assert result.returncode == 1
    assert _must_git(release_repo.root, "rev-parse", "HEAD") == release_repo.start
    assert _must_git(release_repo.root, "status", "--porcelain") == ""
    assert _must_git(release_repo.root, "tag", "--list", "v0.16.2") == ""


def test_signing_failure_rolls_back_commit_and_tag(tmp_path: Path) -> None:
    release_repo = _release_repo(tmp_path)
    release_repo.key.unlink()

    result = release_repo.transaction("bump", "0.16.2")

    assert result.returncode == 1
    assert _must_git(release_repo.root, "rev-parse", "HEAD") == release_repo.start
    assert _must_git(release_repo.root, "status", "--porcelain") == ""
    assert _must_git(release_repo.root, "tag", "--list", "v0.16.2") == ""


def test_missing_signing_configuration_refuses_before_mutation(tmp_path: Path) -> None:
    release_repo = _release_repo(tmp_path)
    _must_git(release_repo.root, "config", "--unset", "user.signingkey")

    result = release_repo.transaction("bump", "0.16.2")

    assert result.returncode == 1
    assert "missing signing configuration: user.signingkey" in result.stderr
    assert _must_git(release_repo.root, "rev-parse", "HEAD") == release_repo.start
    assert _must_git(release_repo.root, "status", "--porcelain") == ""
    assert _must_git(release_repo.root, "tag", "--list", "v0.16.2") == ""


@pytest.mark.integration
def test_verify_rejects_good_signature_text_when_git_exits_nonzero(tmp_path: Path) -> None:
    release_repo = _release_repo(tmp_path)
    assert release_repo.transaction("bump", "0.16.2").returncode == 0
    _install_git_wrapper(release_repo, verify_exit=1)

    result = release_repo.transaction("verify", "0.16.2", "--tag", "v0.16.2")

    assert result.returncode == 1
    assert "git verify-tag exited 1" in result.stderr


def test_rollback_reports_failed_tag_deletion_and_lingering_tag(tmp_path: Path) -> None:
    release_repo = _release_repo(tmp_path)
    _install_git_wrapper(release_repo, verify_exit=1, delete_exit=42)

    result = release_repo.transaction("bump", "0.16.2")

    assert result.returncode == 1
    assert "release rollback failed" in result.stderr
    assert "tag deletion exited 42" in result.stderr
    assert "local release tag 'v0.16.2' still exists" in result.stderr
    assert _must_git(release_repo.root, "rev-parse", "HEAD") == release_repo.start


def test_rollback_verifies_head_even_when_reset_claims_success(tmp_path: Path) -> None:
    release_repo = _release_repo(tmp_path)
    _install_git_wrapper(release_repo, verify_exit=1, reset_noop=True)

    result = release_repo.transaction("bump", "0.16.2")

    assert result.returncode == 1
    assert "release rollback failed" in result.stderr
    assert "expected rollback target" in result.stderr
    assert _must_git(release_repo.root, "rev-parse", "HEAD") != release_repo.start
    assert _must_git(release_repo.root, "tag", "--list", "v0.16.2") == ""


@pytest.mark.integration
@pytest.mark.parametrize("bad_tag", ["lightweight", "unsigned", "wrong-target", "invalid"])
def test_verify_refuses_unacceptable_local_release_tags(tmp_path: Path, bad_tag: str) -> None:
    release_repo = _release_repo(tmp_path)
    assert release_repo.transaction("bump", "0.16.2").returncode == 0
    repo = release_repo.root
    _must_git(repo, "tag", "-d", "v0.16.2")
    if bad_tag == "lightweight":
        _must_git(repo, "tag", "v0.16.2", "HEAD")
    elif bad_tag == "unsigned":
        _must_git(repo, "-c", "tag.gpgSign=false", "tag", "-a", "v0.16.2", "-m", "unsigned")
    elif bad_tag == "wrong-target":
        _must_git(repo, "tag", "-s", "v0.16.2", "HEAD^", "-m", "wrong target")
    else:
        payload = _must_git(repo, "cat-file", "tag", "v0.16.1")
        old_target = _must_git(repo, "rev-parse", "v0.16.1^{commit}")
        new_target = _must_git(repo, "rev-parse", "HEAD")
        payload = payload.replace(f"object {old_target}", f"object {new_target}")
        payload += "\n-----BEGIN SSH SIGNATURE-----\ninvalid\n-----END SSH SIGNATURE-----\n"
        object_result = _git(repo, "hash-object", "-t", "tag", "-w", "--stdin", input_text=payload)
        assert object_result.returncode == 0, object_result.stderr
        _must_git(repo, "update-ref", "refs/tags/v0.16.2", object_result.stdout.strip())

    result = release_repo.transaction("verify", "0.16.2", "--tag", "v0.16.2")

    assert result.returncode == 1


@pytest.mark.integration
def test_verify_refuses_wrong_version_before_release(tmp_path: Path) -> None:
    release_repo = _release_repo(tmp_path)
    assert release_repo.transaction("bump", "0.16.2").returncode == 0

    result = release_repo.transaction("verify", "0.16.3", "--tag", "v0.16.2")

    assert result.returncode == 1
    assert "project version is '0.16.2', expected '0.16.3'" in result.stderr


@pytest.mark.parametrize("stale_field", ["server", "package", "uvx"])
def test_mcp_check_refuses_stale_release_metadata_and_sync_repairs_it(
    tmp_path: Path, stale_field: str
) -> None:
    release_repo = _release_repo(tmp_path)
    path = release_repo.root / "server.json"
    metadata = json.loads(path.read_text())
    if stale_field == "server":
        metadata["version"] = "0.1.0"
    elif stale_field == "package":
        metadata["packages"][0]["version"] = "0.1.0"
    else:
        publisher = metadata["_meta"]["io.modelcontextprotocol.registry/publisher-provided"]
        publisher["uvxClientConfiguration"]["mcpServers"]["bh"]["args"][1] = (
            "release-fixture==0.1.0"
        )
    path.write_text(json.dumps(metadata))
    command = [sys.executable, str(release_repo.root / "scripts/sync-mcp-version.py")]
    checked = subprocess.run([*command, "--check"], capture_output=True, text=True)
    assert checked.returncode != 0
    assert "server.json is stale" in checked.stderr
    assert json.loads(path.read_text()) == metadata
    subprocess.run(command, check=True, capture_output=True)
    subprocess.run([*command, "--check", "--version", "0.16.1"], check=True, capture_output=True)


def _logging_cz(release_repo: ReleaseRepo, tmp_path: Path) -> Path:
    """A CZ_EXEC wrapper recording every argv, then delegating to the fixture's cz."""
    real = release_repo.environment["CZ_EXEC"]
    log = tmp_path / "cz.log"
    wrapper = tmp_path / "cz-logging"
    wrapper.write_text(f'#!/bin/sh\nprintf \'%s\\n\' "$*" >> {log}\nexec {real} "$@"\n')
    wrapper.chmod(0o755)
    release_repo.environment["CZ_EXEC"] = str(wrapper)
    return log


def test_flags_form_reaches_prediction_and_bump_identically(tmp_path: Path) -> None:
    release_repo = _release_repo(tmp_path)
    log = _logging_cz(release_repo, tmp_path)

    # A fix would be 0.16.2; the operator forces MINOR and cz computes the version.
    result = release_repo.transaction("bump", "--", "--increment", "MINOR")

    assert result.returncode == 0, result.stderr
    assert "cz overrides (operator): --increment MINOR" in result.stdout
    assert "release version: 0.17.0" in result.stdout
    dry_run, real = log.read_text().splitlines()
    assert dry_run == "bump --dry-run --get-next --increment MINOR"
    assert real == "bump --changelog --gpg-sign --increment MINOR"
    assert _must_git(release_repo.root, "tag", "--list", "v0.17.0") == "v0.17.0"


def test_no_argument_form_lets_cz_decide(tmp_path: Path) -> None:
    release_repo = _release_repo(tmp_path)
    log = _logging_cz(release_repo, tmp_path)

    result = release_repo.transaction("bump", "--")

    assert result.returncode == 0, result.stderr
    assert "cz overrides" not in result.stdout
    assert "release version: 0.16.2" in result.stdout
    assert log.read_text().splitlines() == [
        "bump --dry-run --get-next",
        "bump --changelog --gpg-sign",
    ]


def test_exact_version_form_is_cz_manual_version(tmp_path: Path) -> None:
    release_repo = _release_repo(tmp_path)
    log = _logging_cz(release_repo, tmp_path)

    result = release_repo.transaction("bump", "--", "0.16.2")

    assert result.returncode == 0, result.stderr
    assert log.read_text().splitlines() == ["bump --changelog --gpg-sign 0.16.2"]
    assert _must_git(release_repo.root, "tag", "--list", "v0.16.2") == "v0.16.2"


def test_version_and_flags_together_are_refused(tmp_path: Path) -> None:
    release_repo = _release_repo(tmp_path)
    log = _logging_cz(release_repo, tmp_path)

    result = release_repo.transaction("bump", "--", "0.16.2", "--increment", "PATCH")

    assert result.returncode == 1
    assert "either an exact version or Commitizen flags" in result.stderr
    assert not log.exists()
    assert _must_git(release_repo.root, "rev-parse", "HEAD") == release_repo.start


def test_existing_local_tag_refuses_exact_version(tmp_path: Path) -> None:
    release_repo = _release_repo(tmp_path)
    _must_git(release_repo.root, "tag", "v0.16.2")

    result = release_repo.transaction("bump", "--", "0.16.2")

    assert result.returncode == 1
    assert "already exists" in result.stderr
    assert _must_git(release_repo.root, "rev-parse", "HEAD") == release_repo.start


@pytest.mark.parametrize(
    ("current", "target", "ok"),
    [
        ("0.28.1", "0.28.2", True),
        ("0.28.1", "0.29.0", True),
        ("0.28.1", "1.0.0", True),
        ("0.28.1", "0.29.0a0", True),
        ("0.28.1", "0.28.2rc0", True),
        ("0.28.1", "1.0.0b0", True),
        ("0.29.0a0", "0.29.0a1", True),
        ("0.29.0a0", "0.29.0", True),
        ("0.29.0a1", "0.29.0b0", True),
        ("0.29.0rc0", "0.29.0rc1", True),
        ("0.28.1", "0.28.1", False),
        ("0.28.1", "0.28.0", False),
        ("0.28.1", "0.28.3", False),
        ("0.28.1", "0.30.0", False),
        ("0.28.1", "2.0.0", False),
        ("0.28.1", "v0.28.2", False),
        ("0.28.1", "0.28.2.0", False),
        ("0.28.1", "0.28.02", False),
        ("0.28.1", "0.28.2-rc1", False),
        ("0.28.1", "", False),
        ("0.28.1", "0.29.0a1", False),
        ("0.29.0a1", "0.29.1", False),
        ("0.29.0a1", "0.29.0a3", False),
        ("0.29.0b1", "0.29.0a2", False),
        ("0.29.0a1", "0.29.1a0", False),
    ],
)
def test_check_successor_table(current: str, target: str, ok: bool) -> None:
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "release_transaction", ROOT / "scripts" / "release_transaction.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    if ok:
        module.check_successor(current, target)
    else:
        with pytest.raises(module.Refusal) as info:
            module.check_successor(current, target)
        assert ", ".join(module.allowed_successors(current)) in str(info.value)


@pytest.mark.parametrize(
    "flags",
    [
        ["--dry-run"],
        ["--dry"],
        ["--files-only"],
        ["--no-verify"],
        ["--changelog-to-stdout"],
        ["--tag-format=x$version"],
        ["--increment", "PATCH", "0.9.9"],
        ["--dry-run", "--increment", "PATCH"],
    ],
)
def test_transaction_breaking_flags_are_refused_before_anything_runs(
    tmp_path: Path, flags: list[str]
) -> None:
    release_repo = _release_repo(tmp_path)
    log = _logging_cz(release_repo, tmp_path)

    result = release_repo.transaction("bump", "--", *flags)

    assert result.returncode == 1
    assert "cz override" in result.stderr
    assert not log.exists()
    assert not (tmp_path / "bh.log").exists()
    assert _must_git(release_repo.root, "rev-parse", "HEAD") == release_repo.start


# --- the rollback never resets over work the release did not make (bh-b7ezr8) --------------


def _around_cz(release_repo: ReleaseRepo, tmp_path: Path, *, before: str = "", after: str = ""):
    """Run a person's (or a merge's) shell lines before or after the real bump."""
    real = release_repo.environment["CZ_EXEC"]
    wrapper = tmp_path / "cz-around"
    wrapper.write_text(
        f'#!/bin/sh\ncase "$*" in *--get-next*) exec {real} "$@";; esac\n'
        f'{before}\n{real} "$@" || exit 9\n{after}\n'
    )
    wrapper.chmod(0o755)
    release_repo.environment["CZ_EXEC"] = str(wrapper)


def _way_on(release_repo: ReleaseRepo, stderr: str) -> None:
    """Run the git commands the refusal printed, as printed."""
    lines = [line.strip().split("    (")[0] for line in stderr.splitlines()]
    commands = [line for line in lines if line.startswith("git ")]
    assert commands, stderr
    for line in commands:
        for command in line.split(" && "):
            _must_git(release_repo.root, *shlex.split(command)[1:])


_EDIT = "echo mine > change.txt"
_LANDING = (
    "git switch -qc bead && echo landed > landed.txt && git add landed.txt && "
    "git commit -qm 'fix: a bead' && git switch -q main && "
    "git merge -q --no-ff bead -m 'chore(merge): bead x'"
)


@pytest.mark.parametrize(
    "after",
    [
        f"{_EDIT}; exit 1",  # edited while it ran, then it failed
        f"git update-index --assume-unchanged change.txt; {_EDIT}; exit 1",  # status is silent
        "echo mine > new.txt; git add new.txt; exit 1",  # a reset deletes a staged new file
    ],
)
def test_rollback_refuses_to_reset_over_a_persons_file(tmp_path: Path, after: str) -> None:
    release_repo = _release_repo(tmp_path)
    _around_cz(release_repo, tmp_path, after=after)
    name = "new.txt" if "new.txt" in after else "change.txt"

    result = release_repo.transaction("bump", "0.16.2")

    assert result.returncode == 1
    assert f"local changes: {name}" in result.stderr, result.stderr
    assert (release_repo.root / name).read_text() == "mine\n"
    assert not _must_git(release_repo.root, "tag", "--list", "v0.16.2")
    _way_on(release_repo, result.stderr)
    assert _must_git(release_repo.root, "rev-parse", "HEAD") == release_repo.start
    assert (release_repo.root / name).read_text() == "mine\n"


def test_the_printed_reset_refuses_once_something_has_landed(tmp_path: Path) -> None:
    release_repo = _release_repo(tmp_path)
    _around_cz(release_repo, tmp_path, after=f"{_EDIT}; exit 1")
    result = release_repo.transaction("bump", "0.16.2")
    (printed,) = [ln.strip() for ln in result.stderr.splitlines() if "git update-ref" in ln]
    subprocess.run(["sh", "-c", _LANDING], cwd=release_repo.root, check=True)
    landed = _must_git(release_repo.root, "rev-parse", "HEAD")

    pasted = subprocess.run(["sh", "-c", printed], cwd=release_repo.root, check=False)

    assert pasted.returncode != 0
    assert _must_git(release_repo.root, "rev-parse", "HEAD") == landed


def test_rollback_keeps_an_edit_the_release_commit_took(tmp_path: Path) -> None:
    release_repo = _release_repo(tmp_path)
    _around_cz(release_repo, tmp_path, before=_EDIT)

    result = release_repo.transaction("bump", "0.16.2")

    assert "taken into the release commit: change.txt" in result.stderr, result.stderr
    assert _must_git(release_repo.root, "show", "HEAD:change.txt") == "mine"
    _way_on(release_repo, result.stderr)
    assert _must_git(release_repo.root, "status", "--porcelain") == "M change.txt"
    assert (release_repo.root / "change.txt").read_text() == "mine\n"


@pytest.mark.parametrize("when", ["before", "after"])
def test_the_way_back_keeps_a_landed_merge_and_the_next_bump_works(
    tmp_path: Path, when: str
) -> None:
    release_repo = _release_repo(tmp_path)
    real = release_repo.environment["CZ_EXEC"]
    edit = "rm change.txt"  # a deletion the release commit takes: it must come back deleted
    lines = {"before": f"{_LANDING}\n{edit}", "after": f"{_LANDING}\nexit 1"}
    _around_cz(release_repo, tmp_path, **{when: lines[when]})

    result = release_repo.transaction("bump", "0.16.2")

    assert "commit made during the release:" in result.stderr, result.stderr
    assert "chore(merge): bead x" in result.stderr
    merge = _must_git(release_repo.root, "log", "--merges", "--format=%H", "-1")
    _way_on(release_repo, result.stderr)
    assert _must_git(release_repo.root, "log", "--merges", "--format=%H", "-1") == merge
    assert _must_git(release_repo.root, "show", "HEAD:pyproject.toml").count("0.16.1") == 1
    if when == "before":
        assert _must_git(release_repo.root, "status", "--porcelain") == "D change.txt"
        _must_git(release_repo.root, "commit", "-qam", "chore: the person's own deletion")

    release_repo.environment["CZ_EXEC"] = real
    again = release_repo.transaction("bump", "0.16.2")

    assert again.returncode == 0, again.stderr
    changelog = (release_repo.root / "CHANGELOG.md").read_text()
    assert changelog.count("## v0.16.2") == 1 and "a bead" in changelog


def test_an_edit_to_a_release_file_after_the_release_commit_is_named(tmp_path: Path) -> None:
    release_repo = _release_repo(tmp_path)
    _around_cz(release_repo, tmp_path, after="echo '# mine' >> CHANGELOG.md; exit 1")

    result = release_repo.transaction("bump", "0.16.2")

    assert "edited after the release commit: CHANGELOG.md" in result.stderr, result.stderr
    assert "first copy CHANGELOG.md elsewhere" in result.stderr
    assert "# mine" in (release_repo.root / "CHANGELOG.md").read_text()


def test_a_persons_commit_that_took_the_new_version_is_not_taken_for_the_release(
    tmp_path: Path,
) -> None:
    release_repo = _release_repo(tmp_path)
    wrapper = tmp_path / "cz-taken"
    real = release_repo.environment["CZ_EXEC"]
    wrapper.write_text(
        f'#!/bin/sh\ncase "$*" in *--get-next*) exec {real} "$@";; esac\n'
        "sed -i s/0.16.1/0.16.2/ pyproject.toml; git commit -qam 'docs: my own'; exit 1\n"
    )
    wrapper.chmod(0o755)
    release_repo.environment["CZ_EXEC"] = str(wrapper)

    result = release_repo.transaction("bump", "0.16.2")

    assert "docs: my own" in result.stderr, result.stderr
    assert "a commit above holds the new version" in result.stderr
    assert _must_git(release_repo.root, "log", "-1", "--format=%s") == "docs: my own"


@pytest.mark.parametrize("when", ["before", "after"])
def test_rollback_refuses_after_a_branch_switch(tmp_path: Path, when: str) -> None:
    release_repo = _release_repo(tmp_path)
    _must_git(release_repo.root, "branch", "older", "HEAD~1")
    older = _must_git(release_repo.root, "rev-parse", "older")
    lines = {"before": "git switch -q older", "after": "git switch -q older; exit 1"}
    _around_cz(release_repo, tmp_path, **{when: lines[when]})

    result = release_repo.transaction("bump", "0.16.2")

    assert "started on main, and older is checked out now" in result.stderr, result.stderr
    _way_on(release_repo, result.stderr)
    assert _must_git(release_repo.root, "rev-parse", "older") == older
    assert _must_git(release_repo.root, "symbolic-ref", "--short", "HEAD") == "main"
    assert _must_git(release_repo.root, "status", "--porcelain") == ""
    assert _must_git(release_repo.root, "show", "HEAD:pyproject.toml").count("0.16.1") == 1
