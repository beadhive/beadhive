"""The validator path set and validator_digest(commit) (remote-verdict trust ADR, section 4).

The digest is the sha256 of the sorted ``<path> <blob id>`` lines of the path set at one commit.
It is deterministic, changes when any file in the set changes, and only then.  The set covers
the verdict writer's whole import closure.  Git runs only in throwaway repos under ``tmp_path``.
"""

from __future__ import annotations

import ast
import hashlib
import subprocess
from pathlib import Path

import pytest

from beadhive.modules.work.application.validator_digest import read_tree, validator_digest
from beadhive.modules.work.domain import validator_digest as domain
from beadhive.modules.work.domain.validator_digest import (
    VALIDATOR_TOOLING_PATHS,
    TreeEntry,
    ValidatorDigest,
    ValidatorDigestError,
    select_validator_blobs,
    validator_digest_lines,
    validator_paths,
)

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ".github/workflows/validate-dispatch.yml"
OUTSIDE = (
    "README.md",
    # The candidate's front door and shim: the validator never runs them (bh-08gx1e).
    "scripts/isolate",
    "scripts/hermetic.sh",
    "src/beadhive/validation_records.py",
    "scripts/validate_runner.py.orig",
    ".github/actions/validate-setup-extra/action.yml",
    ".github/workflows/validate.yml",
    "src/beadhive/modules/work/domain/impact.py",
)


@pytest.fixture
def git_env(monkeypatch):
    # Hermetic git: no system or user config (no signing, no hooks), fixed identity and dates.
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    for who in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{who}_NAME", "planted")
        monkeypatch.setenv(f"GIT_{who}_EMAIL", "planted@example.invalid")
        monkeypatch.setenv(f"GIT_{who}_DATE", "2026-12-14T00:00:00+00:00")


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


def _files_for(paths) -> dict[str, str]:
    files = {}
    for entry in paths:
        if entry.endswith("/"):
            files[entry + "action.yml"] = f"planted {entry}action.yml\n"
            files[entry + "lib/helper.sh"] = f"planted {entry}lib/helper.sh\n"
        else:
            files[entry] = f"planted {entry}\n"
    for path in OUTSIDE:
        files[path] = f"planted outside {path}\n"
    return files


def _write(repo: Path, files: dict[str, str]) -> None:
    for path, text in files.items():
        target = repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)


def _commit(repo: Path, message: str = "planted") -> str:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "--allow-empty", "-m", message)
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture
def validator_repo(tmp_path, git_env):
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    _write(repo, _files_for(validator_paths(WORKFLOW)))
    return repo, _commit(repo)


# ---- the pure rule --------------------------------------------------------------------------


def test_the_path_set_is_the_tooling_plus_the_workflow():
    paths = validator_paths(WORKFLOW)
    assert set(paths) == {WORKFLOW, *VALIDATOR_TOOLING_PATHS}
    assert list(paths) == sorted(paths)
    # The ADR's named members (section 4).
    for member in (
        ".github/actions/validate-setup/",
        "scripts/validate_runner.py",
        "scripts/validate_shard_plugin.py",
        "src/beadhive/bootstrap/remote_validation.py",
        "src/beadhive/modules/work/domain/remote_validation.py",
        "src/beadhive/modules/work/domain/advisory_verdict.py",
    ):
        assert member in paths


@pytest.mark.parametrize("workflow", ["validate.yml", "../x.yml", ".github/workflows/x.txt", ""])
def test_a_workflow_outside_a_workflows_directory_is_refused(workflow):
    with pytest.raises(ValidatorDigestError):
        validator_paths(workflow)


def test_the_digest_is_sha256_of_sorted_path_blob_lines():
    blobs = {"b/x": "1" * 40, "a/y": "2" * 40, "a/x": "3" * 40}
    text = validator_digest_lines(blobs)
    assert text == f"a/x {'3' * 40}\na/y {'2' * 40}\nb/x {'1' * 40}\n"
    assert domain.validator_digest_of(blobs) == hashlib.sha256(text.encode()).hexdigest()
    digest = ValidatorDigest.of("c" * 40, blobs)
    assert digest.paths == ("a/x", "a/y", "b/x")
    assert digest.to_json() == {"digest": digest.digest, "paths": ["a/x", "a/y", "b/x"]}


def test_selection_fails_closed():
    blob = "1" * 40
    entries = [TreeEntry("100644", "blob", blob, "a.py"), TreeEntry("100644", "blob", blob, "d/x")]
    assert select_validator_blobs(entries, ["a.py", "d/"]) == {"a.py": blob, "d/x": blob}
    with pytest.raises(ValidatorDigestError, match="absent"):
        select_validator_blobs(entries, ["a.py", "missing.py"])
    with pytest.raises(ValidatorDigestError, match="absent"):
        select_validator_blobs(entries, ["e/"])
    with pytest.raises(ValidatorDigestError, match="commit"):
        select_validator_blobs([TreeEntry("160000", "commit", blob, "d/sub")], ["d/"])
    with pytest.raises(ValidatorDigestError):
        select_validator_blobs([TreeEntry("100644", "blob", blob, "d/a\nb")], ["d/"])


@pytest.mark.parametrize("mode", ["120000", "040000", "100664", "160000", ""])
def test_selection_refuses_a_covered_blob_that_is_not_a_regular_file(mode):
    # A symlink's blob is its link text: digesting it would be blind to the link's target.
    blob = "1" * 40
    regular = TreeEntry("100755", "blob", blob, "d/run.sh")
    assert select_validator_blobs([regular], ["d/"]) == {"d/run.sh": blob}
    with pytest.raises(ValidatorDigestError, match="not a regular file"):
        select_validator_blobs([regular, TreeEntry(mode, "blob", blob, "d/link")], ["d/"])
    with pytest.raises(ValidatorDigestError, match="not a regular file"):
        select_validator_blobs([TreeEntry(mode, "blob", blob, "a.py")], ["a.py"])
    # Outside the path set the mode is irrelevant.
    assert select_validator_blobs(
        [regular, TreeEntry(mode, "blob", blob, "elsewhere/link")], ["d/"]
    ) == {"d/run.sh": blob}


# ---- at a commit ----------------------------------------------------------------------------


def test_the_digest_at_a_commit_is_deterministic(validator_repo, tmp_path):
    repo, commit = validator_repo
    first = validator_digest(commit, workflow=WORKFLOW, repo=repo)
    assert validator_digest(commit, workflow=WORKFLOW, repo=repo) == first
    # The same content in another repository (another commit id) has the same digest.
    other = tmp_path / "other"
    subprocess.run(["git", "init", "-q", "-b", "main", str(other)], check=True)
    _write(other, _files_for(validator_paths(WORKFLOW)))
    _write(other, {"unrelated.txt": "differs\n"})
    other_commit = _commit(other, "another history")
    assert other_commit != commit
    assert validator_digest(other_commit, workflow=WORKFLOW, repo=other).digest == first.digest


def test_the_digest_is_computed_from_git_blob_ids(validator_repo):
    repo, commit = validator_repo
    result = validator_digest(commit, workflow=WORKFLOW, repo=repo)
    lines = "".join(
        f"{path} {_git(repo, 'rev-parse', f'{commit}:{path}')}\n" for path in result.paths
    )
    assert result.digest == hashlib.sha256(lines.encode()).hexdigest()
    assert result.commit == commit
    assert ".github/actions/validate-setup/lib/helper.sh" in result.paths
    assert not set(OUTSIDE) & set(result.paths)


def _changed_files() -> list[str]:
    files = _files_for(validator_paths(WORKFLOW))
    return [path for path in files if path not in OUTSIDE]


@pytest.mark.parametrize("path", _changed_files())
def test_changing_any_file_in_the_set_changes_the_digest(validator_repo, path):
    repo, commit = validator_repo
    before = validator_digest(commit, workflow=WORKFLOW, repo=repo).digest
    _write(repo, {path: f"changed {path}\n"})
    after = validator_digest(_commit(repo), workflow=WORKFLOW, repo=repo).digest
    assert after != before


def test_adding_a_file_under_a_directory_entry_changes_the_digest(validator_repo):
    repo, commit = validator_repo
    before = validator_digest(commit, workflow=WORKFLOW, repo=repo).digest
    _write(repo, {".github/actions/validate-setup/new.sh": "planted\n"})
    assert validator_digest(_commit(repo), workflow=WORKFLOW, repo=repo).digest != before


@pytest.mark.parametrize("path", OUTSIDE)
def test_changing_a_file_outside_the_set_keeps_the_digest(validator_repo, path):
    repo, commit = validator_repo
    before = validator_digest(commit, workflow=WORKFLOW, repo=repo)
    _write(repo, {path: f"changed {path}\n", "brand/new/file.py": "planted\n"})
    after = validator_digest(_commit(repo), workflow=WORKFLOW, repo=repo)
    assert after.commit != commit
    assert (after.digest, after.paths) == (before.digest, before.paths)


def test_another_workflow_is_another_validator(validator_repo):
    repo, commit = validator_repo
    _write(repo, {".github/workflows/other.yml": f"planted {WORKFLOW}\n"})
    commit = _commit(repo)
    ours = validator_digest(commit, workflow=WORKFLOW, repo=repo)
    theirs = validator_digest(commit, workflow=".github/workflows/other.yml", repo=repo)
    assert ours.digest != theirs.digest


def test_a_missing_or_unnamed_commit_is_a_failure_not_a_skip(validator_repo):
    repo, _commit_id = validator_repo
    with pytest.raises(ValidatorDigestError, match="not available"):
        validator_digest("f" * 40, workflow=WORKFLOW, repo=repo)
    for name in ("main", "HEAD", "abc1234", "F" * 40):
        with pytest.raises(ValidatorDigestError, match="full object id"):
            validator_digest(name, workflow=WORKFLOW, repo=repo)


def test_a_path_set_file_absent_at_the_commit_is_a_failure(validator_repo):
    repo, _commit_id = validator_repo
    _git(repo, "rm", "-q", "scripts/validate_shard_plugin.py")
    with pytest.raises(ValidatorDigestError, match="validate_shard_plugin"):
        validator_digest(_commit(repo), workflow=WORKFLOW, repo=repo)


def test_a_symlink_in_the_path_set_at_the_commit_is_a_failure(validator_repo):
    repo, _commit_id = validator_repo
    (repo / ".github/actions/validate-setup/lib/link.sh").symlink_to("helper.sh")
    with pytest.raises(ValidatorDigestError, match="120000"):
        validator_digest(_commit(repo), workflow=WORKFLOW, repo=repo)


def test_read_tree_uses_the_injected_git(tmp_path):
    calls = []
    blob = "1" * 40

    def fake_git(args, repo):
        calls.append((list(args), repo))
        return 0, f"100644 blob {blob}\tx.py\0".encode()

    assert read_tree("a" * 40, repo=tmp_path, git=fake_git) == [
        TreeEntry("100644", "blob", blob, "x.py")
    ]
    assert calls == [(["ls-tree", "-r", "-z", "--full-tree", "a" * 40 + "^{commit}"], tmp_path)]
    with pytest.raises(ValidatorDigestError, match="unexpected"):
        read_tree("a" * 40, repo=tmp_path, git=lambda args, repo: (0, b"garbage\0"))


# ---- the set covers the writer's import closure ---------------------------------------------


def _module_file(module: str) -> Path | None:
    base = ROOT / "src" / Path(*module.split("."))
    for candidate in (base.with_suffix(".py"), base / "__init__.py"):
        if candidate.is_file():
            return candidate
    return None


def _package_inits(module: str) -> set[Path]:
    parts = module.split(".")
    found = set()
    for end in range(1, len(parts) + 1):
        init = ROOT / "src" / Path(*parts[:end]) / "__init__.py"
        if init.is_file():
            found.add(init)
    return found


def _imports(path: Path, module: str) -> set[str]:
    package = module if path.name == "__init__.py" else module.rpartition(".")[0]
    out = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            out.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                anchor = package.split(".")[: len(package.split(".")) - (node.level - 1)]
                base = ".".join([*anchor, *([node.module] if node.module else [])])
            else:
                base = node.module or ""
            out.add(base)
            out.update(f"{base}.{alias.name}" for alias in node.names)
    return {name for name in out if name == "beadhive" or name.startswith("beadhive.")}


@pytest.mark.reads_repo(paths=["src/beadhive/**", "scripts/**", ".github/actions/**"])
def test_the_path_set_covers_the_verdict_writers_import_closure():
    roots = [
        "beadhive.bootstrap.remote_attestation_writer",
        "beadhive.bootstrap.remote_validation",
        "beadhive.modules.work.application.validator_digest",
    ]
    seen: set[str] = set()
    files: set[Path] = set()
    pending = list(roots)
    while pending:
        module = pending.pop()
        if module in seen:
            continue
        seen.add(module)
        path = _module_file(module)
        if path is None:
            continue  # a name imported from a module, not a module
        files.add(path)
        files.update(_package_inits(module))
        pending.extend(_imports(path, module))
    listed = {path.rstrip("/") for path in VALIDATOR_TOOLING_PATHS}
    missing = sorted(
        str(f.relative_to(ROOT)) for f in files if str(f.relative_to(ROOT)) not in listed
    )
    assert not missing, f"the validator path set misses modules the writer imports: {missing}"
    for entry in VALIDATOR_TOOLING_PATHS:
        assert (ROOT / entry).exists(), f"validator path {entry} does not exist"


@pytest.mark.reads_repo(paths=["scripts/validate_runner.py"])
def test_the_fence_the_runner_builds_and_proves_is_in_the_path_set():
    """bh-08gx1e acceptance row 3: the runner builds its fence from the port and profiles beside
    it (the validator's copies, never the candidate's), so both are validator files: a change to
    either changes the digest (``test_changing_any_file_in_the_set_changes_the_digest``)."""
    from scripts import validate_runner as runner

    for name in (runner.ISOLATION_PORT, runner.ISOLATION_PROFILES, "validate_shard_plugin.py"):
        assert f"scripts/{name}" in VALIDATOR_TOOLING_PATHS, name
    assert "scripts/isolation.py" in _changed_files()
    assert "scripts/isolation-profiles.toml" in _changed_files()
