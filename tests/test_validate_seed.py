"""The seed workflow (bh-17yfzl; trust ADR section 1 condition 9 and Amendment LC, LC.1).

``.github/workflows/validate-seed.yml`` builds the rust key's compile cache from ``main``'s own
tree, saves it by the legs' exact key and has a separate job sign a manifest of it.  These tests
pin what LC.1 asks of it:

- **main only**: the workflow takes no input, every job is guarded by the ref and the event, and
  the guard script (``scripts/validate_seed.py guard``) refuses any other ref, event, input,
  commit or workflow file;
- **separation**: the build job holds no id-token, the signing job checks out and runs nothing;
- **the manifest**: the content digest (``validate_runner.py content-digest``) is deterministic,
  and the manifest is exactly LC.1's five fields in one canonical byte form, checked the same way
  by the build job's script and the signing job's jq;
- **cache-mode**: the seed's build job is the only job of any workflow that declares ``write``,
  and it saves exactly the paths the legs restore.

No network, no GitHub; planted values only, never a credential.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml
from scripts import validate_runner as runner
from scripts import validate_seed as seed

ROOT = Path(__file__).resolve().parents[1]
SEED_PATH = ".github/workflows/validate-seed.yml"
DISPATCH_PATH = ".github/workflows/validate-dispatch.yml"
RELEASE_PATH = ".github/workflows/release.yml"
PROBE_DIR = ".github/probes/validate-seed"
RUNBOOK = "docs/runbooks/validate-seed.md"
GUARD_IF = "${{ github.ref == 'refs/heads/main' && github.event_name == 'workflow_dispatch' }}"
REPOSITORY = "example/example"
SHA = "a" * 40
TREE = "b" * 40
#: Planted manifest values: shapes only.
TOOLCHAIN = "1" * 64
LOCK = "2" * 64
CONTENT = "3" * 64
CACHE_KEY = f"bh-validate-rust-leg-3-of-5-linux-x64-toolchain-{'1' * 24}-lock-{'2' * 24}"

reads_seed = pytest.mark.reads_repo(paths=[SEED_PATH])
reads_workflows = pytest.mark.reads_repo(paths=[".github/workflows/**"])


def _workflow(path: str = SEED_PATH) -> dict:
    document = yaml.safe_load((ROOT / path).read_text(encoding="utf-8"))
    document["on"] = document.pop(True)  # YAML 1.1 reads the `on` key as true
    return document


def _steps(job: dict) -> list[dict]:
    return job.get("steps", [])


def _run_text(job: dict) -> str:
    return "\n".join(str(step.get("run", "")) for step in _steps(job))


# ---- the guard script -----------------------------------------------------------------------


def _env(**changes: str) -> dict[str, str]:
    env = {
        "GITHUB_EVENT_NAME": "workflow_dispatch",
        "GITHUB_REF": "refs/heads/main",
        "GITHUB_SHA": SHA,
        "GITHUB_WORKFLOW_SHA": SHA,
        "GITHUB_REPOSITORY": REPOSITORY,
        "GITHUB_WORKFLOW_REF": f"{REPOSITORY}/{seed.SEED_WORKFLOW}@refs/heads/main",
    }
    env.update(changes)
    return {k: v for k, v in env.items() if v is not None}


def _event(**changes: object) -> dict:
    event = {"ref": "refs/heads/main", "repository": {"default_branch": "main"}, "inputs": None}
    event.update(changes)
    return event


def test_the_guard_takes_a_dispatch_on_main_with_no_input():
    assert seed.guard_problems(_env(), _event()) == []
    assert seed.guard_problems(_env(), _event(inputs={})) == []
    no_inputs = _event()
    del no_inputs["inputs"]
    assert seed.guard_problems(_env(), no_inputs) == []


@pytest.mark.parametrize(
    ("env", "event", "reason"),
    [
        (_env(GITHUB_EVENT_NAME="push"), _event(), "event is 'push'"),
        (_env(GITHUB_EVENT_NAME="pull_request_target"), _event(), "not workflow_dispatch"),
        (_env(GITHUB_REF="refs/heads/feature"), _event(), "ref is 'refs/heads/feature'"),
        (_env(GITHUB_REF="refs/heads/main-x"), _event(), "ref is 'refs/heads/main-x'"),
        (_env(GITHUB_REF="refs/tags/main"), _event(), "ref is 'refs/tags/main'"),
        (_env(GITHUB_REF=None), _event(), "ref is '(unset)'"),
        (_env(), _event(ref="refs/heads/bh/validate/x"), "the event's ref"),
        (_env(), _event(repository={"default_branch": "trunk"}), "default branch is 'trunk'"),
        (_env(), _event(repository=None), "default branch is None"),
        (_env(), _event(inputs={"sha": SHA}), "inputs ['sha']: a seed never takes a candidate"),
        (_env(), _event(inputs={"wrapper": SHA, "bead": "bh-x"}), "inputs ['bead', 'wrapper']"),
        (_env(), _event(inputs=["sha"]), "inputs ['list']"),
        (_env(), None, "the event payload is missing"),
        (_env(GITHUB_WORKFLOW_SHA="c" * 40), _event(), "not the workflow's own commit"),
        (_env(GITHUB_SHA="not-a-sha"), _event(), "GITHUB_SHA is not a commit id"),
        (
            _env(
                GITHUB_WORKFLOW_REF=f"{REPOSITORY}/.github/workflows/validate.yml@refs/heads/main"
            ),
            _event(),
            "the workflow is",
        ),
        (
            _env(GITHUB_WORKFLOW_REF=f"{REPOSITORY}/{seed.SEED_WORKFLOW}@refs/heads/other"),
            _event(),
            "the workflow is",
        ),
        (_env(GITHUB_REPOSITORY=""), _event(), "the workflow is"),
    ],
)
def test_the_guard_refuses_anything_but_a_seed(env, event, reason):
    problems = seed.guard_problems(env, event)
    assert any(reason in problem for problem in problems), problems


def _git_repo(path: Path) -> tuple[str, str]:
    path.mkdir()
    git = ["git", "-C", str(path), "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    subprocess.run([*git[:3], "init", "-q"], check=True)
    (path / "f").write_text("planted\n")
    subprocess.run([*git[:3], "add", "f"], check=True)
    subprocess.run([*git, "commit", "-qm", "planted", "--no-gpg-sign"], check=True)

    def rev(name: str) -> str:
        done = subprocess.run([*git[:3], "rev-parse", name], check=True, capture_output=True)
        return done.stdout.decode().strip()

    return rev("HEAD"), rev("HEAD^{tree}")


def _guard_cli(tmp_path, monkeypatch, env: dict, event: object, *extra: str) -> tuple[int, str]:
    for name in list(os.environ):
        if name.startswith("GITHUB_"):
            monkeypatch.delenv(name)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    event_path = tmp_path / "event.json"
    event_path.write_text(json.dumps(event))
    output = tmp_path / "github-output"
    output.write_text("")
    rc = seed.main(
        ["guard", "--event-path", str(event_path), "--github-output", str(output), *extra]
    )
    return rc, output.read_text()


def test_the_guard_cli_passes_a_seed_and_reports_its_commit_and_tree(tmp_path, monkeypatch):
    sha, tree = _git_repo(tmp_path / "checkout")
    env = _env(GITHUB_SHA=sha, GITHUB_WORKFLOW_SHA=sha)
    rc, output = _guard_cli(
        tmp_path, monkeypatch, env, _event(), "--checkout", str(tmp_path / "checkout")
    )
    assert rc == 0
    assert output.splitlines() == [f"sha={sha}", f"tree={tree}"]


def test_the_guard_cli_refuses_with_one_error_line_per_reason(tmp_path, monkeypatch, capsys):
    env = _env(GITHUB_EVENT_NAME="push", GITHUB_REF="refs/heads/bh/validate/probe")
    rc, output = _guard_cli(tmp_path, monkeypatch, env, _event(inputs={"sha": SHA}))
    assert rc == 1
    assert output == ""  # no output: nothing downstream can read a refused run as a seed
    errors = [line for line in capsys.readouterr().out.splitlines() if line]
    assert errors and all(line.startswith("::error title=seed refused::") for line in errors)
    assert any("ref is 'refs/heads/bh/validate/probe'" in line for line in errors)
    assert any("event is 'push'" in line for line in errors)
    assert any("inputs ['sha']" in line for line in errors)


def test_the_guard_cli_refuses_a_checkout_of_another_commit(tmp_path, monkeypatch, capsys):
    sha, _ = _git_repo(tmp_path / "checkout")
    env = _env(GITHUB_SHA="c" * 40, GITHUB_WORKFLOW_SHA="c" * 40)
    rc, _ = _guard_cli(
        tmp_path, monkeypatch, env, _event(), "--checkout", str(tmp_path / "checkout")
    )
    assert rc == 1
    assert "does not have GITHUB_SHA checked out" in capsys.readouterr().out
    assert sha != "c" * 40


def test_the_guard_cli_refuses_an_unreadable_event(tmp_path, monkeypatch, capsys):
    for name in list(os.environ):
        if name.startswith("GITHUB_"):
            monkeypatch.delenv(name)
    for name, value in _env().items():
        monkeypatch.setenv(name, value)
    (tmp_path / "event.json").write_text("{not json")
    assert seed.main(["guard", "--event-path", str(tmp_path / "event.json")]) == 1
    assert "the event payload is missing" in capsys.readouterr().out


# ---- the content digest (validate_runner.py content-digest) ---------------------------------

MTIME = 1_766_000_000


def _plant_tree(base: Path, order: list[str] | None = None) -> None:
    files = {
        "candidate/target/debug/app": (b"\x7fELF planted", 0o755),
        "candidate/target/debug/.fingerprint/app-1/dep": (b"fingerprint", 0o644),
        "candidate/target/CACHEDIR.TAG": (b"Signature: planted\n", 0o644),
        "home/.cargo/registry/cache/index.crates.io/a-1.0.0.crate": (b"crate bytes", 0o644),
    }
    for name in order or list(files):
        data, mode = files[name]
        path = base / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        path.chmod(mode)
        os.utime(path, (MTIME, MTIME))
    (base / "candidate/target/debug/incremental").mkdir(parents=True, exist_ok=True)
    os.symlink("app", base / "candidate/target/debug/app-link")


def _digest(base: Path, paths=runner.COMPILE_CACHE_PATHS) -> str:
    return runner.content_digest(list(paths), base=base, home=base / "home").digest


def test_the_content_digest_is_deterministic_for_the_same_tree(tmp_path):
    _plant_tree(tmp_path / "one")
    first = _digest(tmp_path / "one")
    assert re.fullmatch(r"[0-9a-f]{64}", first)
    assert _digest(tmp_path / "one") == first  # same tree twice -> same digest
    _plant_tree(tmp_path / "two", order=list(reversed(list(_files_order()))))
    assert _digest(tmp_path / "two") == first  # creation order and location do not matter
    shutil.copytree(tmp_path / "one", tmp_path / "three", symlinks=True)  # copy2 keeps mtimes
    assert _digest(tmp_path / "three") == first


def _files_order() -> list[str]:
    return [
        "candidate/target/debug/app",
        "candidate/target/debug/.fingerprint/app-1/dep",
        "candidate/target/CACHEDIR.TAG",
        "home/.cargo/registry/cache/index.crates.io/a-1.0.0.crate",
    ]


@pytest.mark.parametrize(
    "change",
    [
        "a byte",
        "an mtime",
        "the executable bit",
        "an empty directory",
        "a symlink target",
        "a new file",
        "a renamed file",
    ],
)
def test_the_content_digest_changes_with_the_content(tmp_path, change):
    _plant_tree(tmp_path)
    before = _digest(tmp_path)
    target = tmp_path / "candidate/target"
    app = target / "debug/app"
    if change == "a byte":
        app.write_bytes(b"\x7fELF plantee")
        os.utime(app, (MTIME, MTIME))
    elif change == "an mtime":
        os.utime(app, (MTIME + 1, MTIME + 1))
    elif change == "the executable bit":
        app.chmod(0o644)
    elif change == "an empty directory":
        (target / "debug/new").mkdir()
    elif change == "a symlink target":
        (target / "debug/app-link").unlink()
        os.symlink("CACHEDIR.TAG", target / "debug/app-link")
    elif change == "a new file":
        (tmp_path / "home/.cargo/git/db").mkdir(parents=True)
        (tmp_path / "home/.cargo/git/db/x").write_bytes(b"")
    else:
        app.rename(target / "debug/app2")
    assert _digest(tmp_path) != before


def test_the_content_digest_names_its_roots_in_order_and_records_an_absent_one(tmp_path):
    _plant_tree(tmp_path)
    paths = list(runner.COMPILE_CACHE_PATHS)
    assert _digest(tmp_path, paths) != _digest(tmp_path, [paths[1], paths[0], *paths[2:]])
    assert not (tmp_path / "home/.cargo/git/db").exists()
    absent = _digest(tmp_path)
    (tmp_path / "home/.cargo/git/db").mkdir(parents=True)
    assert _digest(tmp_path) != absent  # an empty root is not an absent one


def test_a_file_name_cannot_forge_another_entry(tmp_path):
    """Fields are NUL-separated: a name holding a field's text is still one name."""
    a = tmp_path / "a" / "candidate/target"
    a.mkdir(parents=True)
    (a / "x - 0 0").write_bytes(b"")
    b = tmp_path / "b" / "candidate/target"
    b.mkdir(parents=True)
    (b / "x").write_bytes(b"")
    for path in (a / "x - 0 0", b / "x"):
        os.utime(path, (0, 0))
    assert _digest(tmp_path / "a", ["candidate/target"]) != _digest(
        tmp_path / "b", ["candidate/target"]
    )


@pytest.mark.parametrize("kind", ["fifo", "symlink root", "file root", "newline", "twice"])
def test_the_content_digest_refuses_what_it_cannot_carry(tmp_path, kind):
    target = tmp_path / "candidate/target"
    paths = ["candidate/target"]
    if kind == "fifo":
        target.mkdir(parents=True)
        os.mkfifo(target / "pipe")
    elif kind == "symlink root":
        (tmp_path / "elsewhere").mkdir()
        (tmp_path / "candidate").mkdir()
        os.symlink(tmp_path / "elsewhere", target)
    elif kind == "file root":
        (tmp_path / "candidate").mkdir()
        target.write_bytes(b"")
    elif kind == "newline":
        target.mkdir(parents=True)
        (target / "a\nb").write_bytes(b"")
    else:
        target.mkdir(parents=True)
        paths = paths * 2
    with pytest.raises(runner.RunnerError):
        runner.content_digest(paths, base=tmp_path, home=tmp_path / "home")


def test_the_content_digest_cli_reports_digest_files_and_bytes(tmp_path, monkeypatch, capsys):
    _plant_tree(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    argv = ["content-digest", "--base", str(tmp_path)]
    for path in runner.COMPILE_CACHE_PATHS:
        argv += ["--path", path]
    assert runner.main(argv) == 0
    out = capsys.readouterr().out.splitlines()
    assert out == [f"content_digest={_digest(tmp_path)}", "files=4", f"bytes={12 + 11 + 19 + 11}"]


# ---- the cache key's full digests -----------------------------------------------------------


def test_the_cache_key_carries_the_first_24_hex_of_the_manifest_digests(tmp_path):
    (tmp_path / "Cargo.lock").write_text("lock\n")
    (tmp_path / "rust-toolchain.toml").write_text('[toolchain]\nchannel = "1.92"\n')
    toolchain, lock = runner.compile_cache_digests(tmp_path, rustc_version="rustc 1.92.0")
    key = runner.compile_cache_key(
        tmp_path,
        key="rust",
        leg=3,
        legs=5,
        rustc_version="rustc 1.92.0",
        os_name="Linux",
        arch="X64",
    )
    assert lock == hashlib.sha256(b"lock\n").hexdigest()
    assert key.endswith(f"-toolchain-{toolchain[:24]}-lock-{lock[:24]}")
    document = seed.seed_manifest(
        cache_key=key,
        content_digest=CONTENT,
        tree=TREE,
        toolchain_digest=toolchain,
        lock_digest=lock,
    )
    assert seed.manifest_problems(document) == []
    (tmp_path / "Cargo.lock").unlink()
    assert runner.compile_cache_digests(tmp_path, rustc_version="rustc 1.92.0") is None


def test_the_cache_key_cli_appends_the_full_digests(tmp_path, capsys):
    argv = ["cache-key", "--key", "rust", "--leg", "1", "--legs", "5", "--checkout", str(tmp_path)]
    assert runner.main(argv) == 0
    assert "toolchain_digest=\nlock_digest=\n" in capsys.readouterr().out  # disabled: empty
    (tmp_path / "Cargo.lock").write_text("lock\n")
    assert runner.main(argv) == 0
    out = capsys.readouterr().out
    assert f"lock_digest={hashlib.sha256(b'lock' + bytes([10])).hexdigest()}" in out
    assert re.search(r"^toolchain_digest=[0-9a-f]{64}$", out, re.MULTILINE)


# ---- the manifest ---------------------------------------------------------------------------


def _manifest(**changes) -> dict:
    document = {
        "cache_key": CACHE_KEY,
        "content_digest": CONTENT,
        "tree": TREE,
        "toolchain_digest": TOOLCHAIN,
        "lock_digest": LOCK,
    }
    document.update(changes)
    return {k: v for k, v in document.items() if v is not None}


def test_the_manifest_is_lc1s_five_fields_in_one_canonical_form(tmp_path, capsys):
    out = tmp_path / "seed/manifest.json"
    argv = ["manifest", "--cache-key", CACHE_KEY, "--content-digest", CONTENT, "--tree", TREE]
    argv += ["--toolchain-digest", TOOLCHAIN, "--lock-digest", LOCK, "--out", str(out)]
    assert seed.main(argv) == 0
    data = out.read_bytes()
    assert json.loads(data) == _manifest()
    assert tuple(json.loads(data)) == seed.MANIFEST_FIELDS  # sorted keys
    assert data == seed.canonical(_manifest()) and not data.endswith(b"\n") and b" " not in data
    assert capsys.readouterr().out == f"manifest_sha256={hashlib.sha256(data).hexdigest()}\n"
    assert seed.main(argv) == 0
    assert out.read_bytes() == data  # deterministic


BAD_MANIFESTS = [
    (_manifest(extra="x"), "fields"),
    (_manifest(tree=None), "fields"),
    (_manifest(content_digest="3" * 63), "content_digest is not 64 lowercase hex"),
    (_manifest(content_digest="A" * 64), "content_digest is not 64 lowercase hex"),
    (_manifest(toolchain_digest=1), "toolchain_digest is not 64 lowercase hex"),
    (_manifest(tree="b" * 39), "tree is not a git object id"),
    (_manifest(cache_key="bh-validate-rust"), "cache_key is not a compile cache key"),
    (_manifest(lock_digest="4" * 64), "cache_key's lock part"),
    (_manifest(toolchain_digest="5" * 64), "cache_key's toolchain part"),
]


@pytest.mark.parametrize(("document", "reason"), BAD_MANIFESTS)
def test_the_manifest_refuses_a_field_of_the_wrong_shape(document, reason):
    assert any(reason in problem for problem in seed.manifest_problems(document))


def test_a_manifest_that_is_not_an_object_is_refused():
    assert seed.manifest_problems(["cache_key"]) == ["the manifest is not an object"]


def _jq_check(document: object, tree: str = TREE) -> bool:
    jq = shutil.which("jq")
    assert jq, "jq is a pinned toolchain tool (scripts/toolchain.toml)"
    program = _signing_step("check")["env"]["MANIFEST_CHECK"]
    done = subprocess.run(  # noqa: S603
        [jq, "-e", "--arg", "tree", tree, program],
        input=json.dumps(document),
        capture_output=True,
        text=True,
        check=False,
    )
    return done.returncode == 0


def _signing_step(step_id: str) -> dict:
    (step,) = [s for s in _steps(_workflow()["jobs"]["sign"]) if s.get("id") == step_id]
    return step


@reads_seed
@pytest.mark.parametrize(("document", "reason"), [(_manifest(), None), *BAD_MANIFESTS])
def test_the_signing_jobs_jq_check_agrees_with_the_build_jobs_script(document, reason):
    assert _jq_check(document) is (reason is None)
    assert (seed.manifest_problems(document) == []) is (reason is None)


@reads_seed
def test_the_signing_jobs_jq_check_refuses_another_tree_and_a_non_object():
    assert _jq_check(_manifest(), tree=TREE) is True
    assert _jq_check(_manifest(), tree="c" * 40) is False
    assert _jq_check(["cache_key"]) is False
    assert _jq_check("manifest") is False


def test_jq_and_the_script_agree_on_the_canonical_bytes():
    jq = shutil.which("jq")
    assert jq
    done = subprocess.run(  # noqa: S603
        [jq, "-jcS", "."],
        input=json.dumps(_manifest(), indent=2).encode(),
        capture_output=True,
        check=True,
    )
    assert done.stdout == seed.canonical(_manifest())


# ---- the cache listing, the leg of a leaf, a green leg --------------------------------------


def _listing(*entries: dict, total: int | None = None) -> dict:
    return {
        "total_count": len(entries) if total is None else total,
        "actions_caches": list(entries),
    }


def test_the_cache_listing_counts_only_the_exact_key_and_ref():
    ref = "refs/heads/main"
    listing = _listing(
        {"key": CACHE_KEY, "ref": ref, "id": 1},
        {"key": f"{CACHE_KEY}-longer", "ref": ref, "id": 2},  # the API filter is a prefix match
        {"key": CACHE_KEY, "ref": "refs/heads/bh/validate/x", "id": 3},
    )
    assert seed.cache_entries(listing, key=CACHE_KEY, ref=ref) == 1
    assert seed.cache_entries(_listing(), key=CACHE_KEY, ref=ref) == 0


@pytest.mark.parametrize(
    "listing",
    [
        _listing({"key": CACHE_KEY, "ref": "refs/heads/main"}, total=2),  # a page is missing
        {"actions_caches": []},
        {"total_count": True, "actions_caches": []},
        _listing("entry"),
        [],
        None,
    ],
)
def test_an_incomplete_or_malformed_cache_listing_is_refused(listing):
    with pytest.raises(seed.SeedError):
        seed.cache_entries(listing, key=CACHE_KEY, ref="refs/heads/main")


def test_the_cache_entries_cli(tmp_path, capsys):
    path = tmp_path / "listing.json"
    path.write_text(json.dumps(_listing({"key": CACHE_KEY, "ref": "refs/heads/main"})))
    argv = ["cache-entries", "--listing", str(path), "--key", CACHE_KEY, "--ref", "refs/heads/main"]
    assert seed.main(argv) == 0
    assert capsys.readouterr().out == "count=1\n"
    path.write_text("{")
    assert seed.main(argv) == 2


RUST_DRY_RUN = """#!/usr/bin/env bash
set -euo pipefail
if [ -f scripts/render_module_inventory.py ]; then
    uv run python scripts/render_module_inventory.py --check
fi
just rust-fmt-check
just rust-lint
just rust-test
just bd-api-v0-client-check
just rust-deny
"""


def test_a_leaf_runs_in_the_leg_the_legs_rule_gives_it():
    def dry_run(recipe: str) -> str:
        assert recipe == "attest-rust"
        return RUST_DRY_RUN

    assert seed.leg_of("rust", 5, "rust-lint", dry_run) == 2
    assert seed.leg_of("rust", 5, "rust-test", dry_run) == 3
    assert seed.leg_of("rust", 2, "rust-test", dry_run) == 1
    with pytest.raises(seed.SeedError, match="has no leaf 'rust-build'"):
        seed.leg_of("rust", 5, "rust-build", dry_run)


def test_the_legs_spec_is_leg_keys():
    assert seed.legs_of("rust:5", "rust") == 5
    assert seed.legs_of("unit:3 rust:4", "rust") == 4
    for spec in ("unit:3", "rust:1", "rust"):
        with pytest.raises(seed.SeedError):
            seed.legs_of(spec, "rust")


def test_only_a_green_leg_that_ran_the_leaf_is_seeded(tmp_path):
    assert seed.leg_ran({"rc": 0, "ran": ["rust-lint"]}, "rust-lint")
    assert not seed.leg_ran({"rc": 101, "ran": ["rust-lint"]}, "rust-lint")
    assert not seed.leg_ran({"rc": 0, "ran": []}, "rust-lint")
    assert not seed.leg_ran({"rc": 0, "ran": "rust-lint"}, "rust-lint")
    assert not seed.leg_ran(None, "rust-lint")
    path = tmp_path / "leg.json"
    path.write_text(json.dumps({"rc": 0, "ran": ["rust-test"]}))
    assert seed.main(["leg-ran", "--leg-json", str(path), "--leaf", "rust-test"]) == 0
    assert seed.main(["leg-ran", "--leg-json", str(path), "--leaf", "rust-lint"]) == 1


# ---- the workflow ---------------------------------------------------------------------------


@reads_seed
def test_the_seed_takes_no_input_and_runs_on_dispatch_only():
    document = _workflow()
    assert document["on"] == {"workflow_dispatch": {}}
    assert seed.SEED_WORKFLOW == SEED_PATH


@reads_seed
def test_every_job_is_guarded_by_the_ref_and_the_event_and_needs_the_guard():
    jobs = _workflow()["jobs"]
    assert set(jobs) == {"guard", "build", "sign"}
    for name, job in jobs.items():
        assert job["if"].startswith(GUARD_IF[:-3]), name
    assert jobs["guard"]["if"] == jobs["build"]["if"] == GUARD_IF
    assert jobs["build"]["needs"] == "guard"
    assert jobs["sign"]["needs"] == ["guard", "build"]
    assert "needs.guard.result == 'success'" in jobs["sign"]["if"]
    guard = _run_text(jobs["guard"])
    assert 'validate_seed.py" guard' in guard
    assert 'validate_seed.py" guard' in _run_text(jobs["build"])  # and again before the build


@reads_seed
def test_the_build_job_holds_no_id_token_and_only_the_signing_job_does():
    document = _workflow()
    assert document["permissions"] == {"contents": "read"}
    jobs = document["jobs"]
    assert jobs["build"]["permissions"] == {"contents": "read", "actions": "read"}
    assert "permissions" not in jobs["guard"]
    assert jobs["sign"]["permissions"] == {
        "contents": "read",
        "id-token": "write",
        "attestations": "write",
    }
    holders = [n for n, j in jobs.items() if "id-token" in (j.get("permissions") or {})]
    assert holders == ["sign"]


@reads_seed
def test_the_signing_job_checks_out_builds_and_runs_nothing_from_the_tree():
    job = _workflow()["jobs"]["sign"]
    uses = [str(step.get("uses", "")) for step in _steps(job) if "uses" in step]
    assert [u.split("@")[0] for u in uses] == [
        "actions/download-artifact",
        "actions/attest",
        "actions/upload-artifact",
    ]
    text = _run_text(job)
    for forbidden in ("tooling", "python", "just ", "cargo", "validate_", "git ", "./"):
        assert forbidden not in text, forbidden
    download = next(s for s in _steps(job) if "download-artifact" in str(s.get("uses")))
    assert set(download["with"]) == {"artifact-ids", "path"}  # by id, never by name
    assert job.get("cache-mode") is None  # the workflow's `none`


@reads_seed
def test_the_signing_job_signs_the_manifest_under_the_seed_predicate_type():
    attest = _signing_step("attest")
    assert attest["with"] == {
        "subject-checksums": "${{ runner.temp }}/seed/subjects.txt",
        "predicate-type": seed.SEED_PREDICATE_TYPE,
        "predicate-path": "${{ runner.temp }}/seed/out/manifest.json",
    }
    check = _signing_step("check")
    assert "repos/$GITHUB_REPOSITORY/git/commits/$GITHUB_SHA" in check["run"]  # its own tree
    assert "jq -jcS" in check["run"] and "cmp -s" in check["run"]  # canonical bytes only


@reads_seed
def test_the_seed_signs_the_content_and_the_key_both_named_the_cache_key(tmp_path):
    """Two subjects, both named the cache key: the content digest, and the sha256 of the key's
    own bytes -- the KEY subject a leg verifies BEFORE it restores anything (bh-envkyx)."""
    check = _signing_step("check")["run"]
    lines = [line for line in check.splitlines() if "subjects.txt" in line or "key_sha256=" in line]
    assert any("printf '%s' \"$cache_key\" | sha256sum" in line for line in lines), lines
    script = tmp_path / "subjects.sh"
    script.write_text(
        "set -euo pipefail\n"
        'cache_key="bh-validate-rust-leg-3-of-5-linux-x64-toolchain-aaa-lock-bbb"\n'
        f'content_digest="{"c" * 64}"\n'
        'RUNNER_TEMP="$1"\n'
        + "\n".join(
            line
            for line in check.splitlines()
            if line.strip().startswith(("key_sha256=", "printf '%s  %s", '>"$RUNNER_TEMP'))
        )
        + "\n"
    )
    (tmp_path / "seed").mkdir()
    subprocess.run(["bash", str(script), str(tmp_path)], check=True)
    key = "bh-validate-rust-leg-3-of-5-linux-x64-toolchain-aaa-lock-bbb"
    written = (tmp_path / "seed" / "subjects.txt").read_text()
    assert written == (f"{'c' * 64}  {key}\n{hashlib.sha256(key.encode()).hexdigest()}  {key}\n")


@reads_workflows
def test_the_seed_predicate_type_is_its_own():
    """The verdicts are SLSA provenance (no custom type); the release has its own type."""
    assert seed.SEED_PREDICATE_TYPE == "https://beadhive.ai/attestation/validation-seed/v1"
    for path in sorted((ROOT / ".github/workflows").glob("*.yml")):
        if path.name != "validate-seed.yml":
            assert seed.SEED_PREDICATE_TYPE not in path.read_text(encoding="utf-8"), path.name
    dispatch = (ROOT / DISPATCH_PATH).read_text(encoding="utf-8")
    assert "predicate-type" not in dispatch


@reads_workflows
def test_the_seed_build_is_the_only_job_of_any_workflow_that_declares_cache_mode_write():
    declared = {}
    for path in sorted((ROOT / ".github/workflows").glob("*.y*ml")):
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
        if document.get("cache-mode") is not None:
            declared[(path.name, None)] = document["cache-mode"]
        for name, job in (document.get("jobs") or {}).items():
            if "cache-mode" in job:
                declared[(path.name, name)] = job["cache-mode"]
    writers = {where for where, mode in declared.items() if mode != "read" and mode != "none"}
    assert writers == {("validate-seed.yml", "build")}
    assert declared[("validate-seed.yml", None)] == "none"


def _leg_restore_paths() -> list[str]:
    leg = _workflow(DISPATCH_PATH)["jobs"]["leg"]
    (restore,) = [s for s in _steps(leg) if s.get("id") == "restore"]
    return restore["with"]["path"].split()


@reads_workflows
def test_the_seed_saves_exactly_the_paths_the_legs_restore_under_their_exact_key():
    build = _workflow()["jobs"]["build"]
    saves = [s for s in _steps(build) if str(s.get("uses", "")).startswith("actions/cache/save@")]
    (save,) = saves
    assert save["with"]["path"].split() == list(runner.COMPILE_CACHE_PATHS) == _leg_restore_paths()
    assert save["with"]["key"] == "${{ steps.cache-key.outputs.cache_key }}"
    digest = next(s for s in _steps(build) if s.get("id") == "digest")
    assert re.findall(r"--path '([^']+)'", digest["run"]) == list(runner.COMPILE_CACHE_PATHS)
    assert 'validate_runner.py" content-digest' in digest["run"]
    uses = [str(s.get("uses", "")) for s in _steps(build)]
    assert not any(u.startswith(("actions/cache@", "actions/cache/restore@")) for u in uses)
    leg_uses = {str(s.get("uses", "")) for s in _steps(_workflow(DISPATCH_PATH)["jobs"]["leg"])}
    (restore_pin,) = [u for u in leg_uses if u.startswith("actions/cache/restore@")]
    assert save["uses"].split("@")[1] == restore_pin.split("@")[1]  # one actions/cache commit


@reads_workflows
def test_the_seed_runs_the_legs_as_validate_dispatch_does():
    seed_doc, dispatch = _workflow(), _workflow(DISPATCH_PATH)
    for name in ("FENCE_NOT_APPLICABLE_KEYS", "LEG_KEYS", "BH_VALIDATION_UV_RECLAIM", "NO_COLOR"):
        assert seed_doc["env"][name] == dispatch["env"][name], name
    build = seed_doc["jobs"]["build"]
    text = _run_text(build)
    assert 'validate_runner.py" leg --key "$SEED_KEY"' in text
    assert "--cache-mode none" in text  # the seed's own leg restored nothing
    assert 'validate_runner.py" cache-key' in text
    checkouts = [s for s in _steps(build) if str(s.get("uses", "")).startswith("actions/checkout@")]
    assert [(s["with"]["ref"], s["with"]["path"]) for s in checkouts] == [
        ("${{ github.workflow_sha }}", "tooling"),
        ("${{ github.sha }}", "candidate"),
    ]
    assert all(s["with"]["persist-credentials"] is False for s in checkouts)
    assert {s.get("uses") for s in _steps(build)} >= {"./tooling/.github/actions/validate-setup"}


@reads_workflows
def test_the_build_matrix_seeds_the_compiling_leaves_and_binds_one_slot_each():
    jobs = _workflow()["jobs"]
    include = jobs["build"]["strategy"]["matrix"]["include"]
    assert include == [{"leaf": "rust-lint", "slot": "lint"}, {"leaf": "rust-test", "slot": "test"}]
    assert jobs["sign"]["strategy"]["matrix"] == {"slot": ["lint", "test"]}
    assert jobs["build"]["outputs"] == {
        f"manifest_id_{e['slot']}": f"${{{{ steps.bind.outputs.manifest_id_{e['slot']} }}}}"
        for e in include
    }


@pytest.mark.reads_repo(paths=["justfile", SEED_PATH])
def test_the_seeded_leaves_are_rust_leaves_in_distinct_legs():
    text = (ROOT / "justfile").read_text(encoding="utf-8")
    body = text.split("\nattest-rust:\n", 1)[1].split("\n\n", 1)[0]
    dry_run = "\n".join(line[4:] for line in body.splitlines())
    legs = seed.legs_of(_workflow()["env"]["LEG_KEYS"], "rust")
    leaves = [e["leaf"] for e in _workflow()["jobs"]["build"]["strategy"]["matrix"]["include"]]
    found = {leaf: seed.leg_of("rust", legs, leaf, lambda _recipe: dry_run) for leaf in leaves}
    assert len(set(found.values())) == len(leaves), found


@reads_workflows
def test_every_action_is_pinned_and_shares_the_repositorys_pins():
    def pins(path: str) -> dict[str, str]:
        found = {}
        for job in _workflow(path)["jobs"].values():
            for step in _steps(job):
                uses = str(step.get("uses", ""))
                if "@" in uses:
                    found.setdefault(uses.split("@")[0], set()).add(uses.split("@")[1])
        return found

    mine = pins(SEED_PATH)
    for action, shas in mine.items():
        (sha,) = shas
        assert re.fullmatch(r"[0-9a-f]{40}", sha), action
    theirs = pins(DISPATCH_PATH) | {"actions/attest": pins(RELEASE_PATH)["actions/attest"]}
    for action in mine:
        if action != "actions/cache/save":
            assert mine[action] == theirs[action], action


# ---- the probe and the runbook --------------------------------------------------------------


@pytest.mark.reads_repo(paths=[f"{PROBE_DIR}/**", SEED_PATH])
def test_the_guard_probe_copies_keep_every_seed_job_byte_for_byte(tmp_path):
    from importlib import util

    spec = util.spec_from_file_location("make_probe", ROOT / PROBE_DIR / "make_probe.py")
    module = util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert (
        module.main(["--push", str(tmp_path / "p.yml"), "--dispatch", str(tmp_path / "d.yml")]) == 0
    )
    original = _workflow()
    for name, trigger in (
        ("p.yml", {"push": {"branches": module.PROBE_BRANCHES}}),
        ("d.yml", None),
    ):
        copy = yaml.safe_load((tmp_path / name).read_text(encoding="utf-8"))
        assert copy["on"] == (trigger or original["on"])
        for job in ("guard", "build", "sign"):
            assert copy["jobs"][job] == original["jobs"][job], (name, job)
        for key in ("permissions", "cache-mode", "env", "concurrency"):
            assert copy[key] == original[key], (name, key)
        probe = copy["jobs"]["probe"]
        assert probe["needs"] == ["guard", "build", "sign"] and probe["if"] == "${{ always() }}"
        assert "id-token" not in probe["permissions"] and probe["cache-mode"] == "none"
    assert module.PROBE_BRANCHES == ["bh/validate/seed-guard-probe-**"]


@pytest.mark.reads_repo(paths=[RUNBOOK])
def test_the_runbook_documents_the_cadence_the_probe_and_the_config_shape():
    text = " ".join((ROOT / RUNBOOK).read_text(encoding="utf-8").split())
    assert "after each release push" in text
    assert "gh workflow run validate-seed.yml --ref main" in text
    assert "seed_identity" in text and "validate-seed.yml@refs/heads/main" in text
    assert "refs/heads/bh/validate/seed-guard-probe-" in text
    assert "validator digest" in text
