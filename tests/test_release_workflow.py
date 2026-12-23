"""Static release-workflow proofs for PyPI artifact provenance."""

from __future__ import annotations

import importlib.util
import re
import shutil
from pathlib import Path
from types import ModuleType

import pytest
from ruamel.yaml import YAML

pytestmark = pytest.mark.reads_repo(paths=["**"])

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW_PATH = ROOT / ".github" / "workflows" / "release.yml"
STABLE_WORKFLOW_PATH = ROOT / ".github" / "workflows" / "promote-stable.yml"
CONTRIBUTING = (ROOT / "CONTRIBUTING.md").read_text()


def _workflow() -> dict:
    return YAML(typ="safe").load(WORKFLOW_PATH)


def _uses(step: dict, action: str) -> bool:
    return str(step.get("uses", "")).startswith(f"{action}@")


def _extras_smoke() -> ModuleType:
    path = ROOT / "scripts" / "release-extras-smoke.py"
    spec = importlib.util.spec_from_file_location("release_extras_smoke", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_build_has_no_oidc_or_publish_capability() -> None:
    build = _workflow()["jobs"]["build"]

    assert build["permissions"] == {"contents": "read"}
    assert "environment" not in build
    assert not any(_uses(step, "pypa/gh-action-pypi-publish") for step in build["steps"])
    assert all("publish" not in str(step.get("run", "")) for step in build["steps"])


def test_no_release_job_restores_a_setup_uv_cache() -> None:
    """uv does not re-hash cached archives, so no release job may restore a shared uv cache.

    An absent enable-cache is not off: setup-uv defaults it to auto, which is on for hosted runners.
    """
    for name, job in _workflow()["jobs"].items():
        for step in job.get("steps", []):
            if _uses(step, "astral-sh/setup-uv"):
                inputs = step.get("with") or {}
                assert inputs.get("enable-cache") is False, (
                    f"{name}: setup-uv enable-cache must be explicitly false (absent == auto == on)"
                )
                assert inputs.get("cache-python") is not True, f"{name}: cache-python is on"


def test_build_checks_and_transfers_exactly_one_wheel_and_sdist() -> None:
    build_steps = _workflow()["jobs"]["build"]["steps"]
    build_commands = "\n".join(str(step.get("run", "")) for step in build_steps)
    transfer = next(step for step in build_steps if _uses(step, "actions/upload-artifact"))

    assert "uv build" in build_commands
    assert "twine check --strict dist/*" in build_commands
    assert 'python -c "import beadhive"' in build_commands
    assert "bh --version" in build_commands
    assert "${#wheels[@]} != 1" in build_commands
    assert "${#sdists[@]} != 1" in build_commands
    assert 'sha256sum "${wheels[@]}" "${sdists[@]}"' in build_commands
    assert transfer["with"] == {
        "name": "python-distributions",
        "path": "dist/*.whl\ndist/*.tar.gz\n",
        "if-no-files-found": "error",
        "retention-days": 7,
    }


def test_publish_receives_only_checked_files_and_does_not_rebuild() -> None:
    publish = _workflow()["jobs"]["publish"]
    receive, upload = publish["steps"]

    assert "build" in publish["needs"]
    # The pure wheel and sdist from `build`, the three platform wheels from `shim-build`.
    assert receive["with"] == {
        "pattern": "{python-distributions,platform-wheel-*}",
        "path": "dist",
        "merge-multiple": True,
    }
    assert _uses(receive, "actions/download-artifact")
    assert not any("run" in step for step in publish["steps"])
    assert upload["with"]["packages-dir"] == "dist"


def test_publish_is_pinned_trusted_publishing_with_explicit_attestations() -> None:
    publish = _workflow()["jobs"]["publish"]
    upload = publish["steps"][-1]
    action = upload["uses"]

    assert publish["environment"] == "pypi-prod"
    assert publish["permissions"] == {"id-token": "write"}
    assert re.fullmatch(r"pypa/gh-action-pypi-publish@[0-9a-f]{40}", action)
    assert upload["with"]["attestations"] is True
    assert "password" not in upload["with"]
    assert "user" not in upload["with"]


def test_downstream_release_jobs_wait_for_attested_publish() -> None:
    jobs = _workflow()["jobs"]

    # The tap formula pours the bottles from this tag's GitHub Release (bh-3tjsnq).
    assert jobs["homebrew-tap"]["needs"] == ["publish", "github-release"]
    assert jobs["latest"]["needs"] == "publish"


def test_both_channels_check_the_target_tags_nix_toolchain_before_push() -> None:
    latest = "\n".join(str(step.get("run", "")) for step in _workflow()["jobs"]["latest"]["steps"])
    stable_workflow = YAML(typ="safe").load(STABLE_WORKFLOW_PATH)
    stable = "\n".join(
        str(step.get("run", "")) for step in stable_workflow["jobs"]["promote"]["steps"]
    )

    # Each channel is held to its own bd (bh-evydg6): latest ships 1.4.0, stable the 1.3.4 refuge.
    command = 'python3 scripts/check-channel-toolchain.py --ref "${TAG}" --channel'
    assert f"{command} latest --verify-bh" in latest
    assert "--channel stable" not in latest
    assert "--channel latest" not in stable
    assert latest.index(command) < latest.index('git push origin "${tag_sha}:refs/heads/latest"')
    assert f"{command} stable --verify-bh" in stable
    assert stable.index(command) < stable.index("scripts/promote-stable.py promote")


def test_release_moves_only_latest() -> None:
    """release.yml never names `stable`: promotion is promote-stable.yml's, by the operator."""
    for name, job in _workflow()["jobs"].items():
        text = "\n".join(str(step.get("run", "")) for step in job.get("steps", []))
        assert "refs/heads/stable" not in text, name
        assert "--channel stable" not in text, name
    pushes = [
        line
        for job in _workflow()["jobs"].values()
        for step in job.get("steps", [])
        for line in str(step.get("run", "")).splitlines()
        if "git push" in line and "refs/heads/" in line
    ]
    assert pushes and all("refs/heads/latest" in line for line in pushes)


def test_pypi_environment_is_not_documented_as_an_approval_gate() -> None:
    paths = [
        *sorted((ROOT / ".github" / "workflows").glob("*.yml")),
        *sorted((ROOT / "docs").rglob("*.md")),
    ]

    for path in paths:
        prose = " ".join(path.read_text().lower().replace("`", "").split())
        assert not re.search(r"pypi-prod.{0,100}approval", prose), path.relative_to(ROOT)
        assert not re.search(r"approval.{0,100}pypi-prod", prose), path.relative_to(ROOT)
        assert not re.search(r"human gate.{0,100}pypi-prod", prose), path.relative_to(ROOT)
        assert not re.search(r"pypi-prod.{0,100}human gate", prose), path.relative_to(ROOT)


def test_release_docs_distinguish_git_and_distribution_signatures() -> None:
    assert "Signed commits and signed\nrelease tags" in CONTRIBUTING
    assert "PEP 740 attestations authenticate the `.whl` and `.tar.gz` files" in CONTRIBUTING
    assert (
        CONTRIBUTING.count(
            "uvx pypi-attestations verify pypi \\\n"
            "  --repository https://github.com/beadhive/beadhive"
        )
        == 2
    )
    assert "pypi:beadhive-0.16.2-py3-none-any.whl" in CONTRIBUTING
    assert "pypi:beadhive-0.16.2.tar.gz" in CONTRIBUTING
    assert "PyPI's Integrity API" in CONTRIBUTING


def test_mcp_publication_waits_for_pypi_and_uses_oidc_without_secrets() -> None:
    job = _workflow()["jobs"]["mcp-registry"]
    commands = "\n".join(str(step.get("run", "")) for step in job["steps"])
    assert job["needs"] == "publish"
    assert job["permissions"] == {"contents": "read", "id-token": "write"}
    assert "startsWith(github.ref, 'refs/tags/v')" == job["if"]
    assert "sync-mcp-version.py --check --version" in commands
    assert "sha256sum --check" in commands
    assert commands.index("login github-oidc") < commands.index("publish server.json")
    assert "secrets." not in commands


def test_build_smoke_asserts_wheel_digest_equals_installed_release() -> None:
    steps = _workflow()["jobs"]["build"]["steps"]
    step = next(s for s in steps if "installed_release" in str(s.get("run", "")))
    run = step["run"]

    assert "scripts/release-manifest.py dist/*.whl" in run
    assert 'installed_release()["digest"]' in run
    assert '"$wheel_digest" != "$installed_digest"' in run
    assert "exit 1" in run
    assert steps.index(step) < next(
        i for i, s in enumerate(steps) if _uses(s, "actions/upload-artifact")
    )


def test_build_smokes_the_bare_and_extra_installs_before_publication() -> None:
    """bh-lrs9v: `publish` needs `build`, and the extras smoke runs in `build` before the
    distributions are transferred, so a failing isolated install fails the tag pre-publish."""
    workflow = _workflow()
    steps = workflow["jobs"]["build"]["steps"]
    step = next(s for s in steps if "release-extras-smoke.py" in str(s.get("run", "")))

    assert step["run"].strip() == "python3 scripts/release-extras-smoke.py dist/*.whl"
    assert "continue-on-error" not in step
    assert steps.index(step) < next(
        i for i, s in enumerate(steps) if _uses(s, "actions/upload-artifact")
    )
    assert "build" in workflow["jobs"]["publish"]["needs"]


def test_extras_smoke_runs_commands_that_import_the_full_cli() -> None:
    """bh-jpaoz: `bh --version` answers before `beadhive.cli` is imported, so typer 0.29.0 broke
    every other command while the smoke stayed green. Each venv must also run commands that import
    the whole CLI and render the hq authority/placement duration options built on typer."""
    commands = _extras_smoke().CLI_COMMANDS

    assert ("--version",) in commands
    assert ("--help",) in commands
    assert ("hq", "authority", "--help") in commands
    assert ("hq", "placement", "--help") in commands


def test_attest_job_signs_manifest_on_tags_only_with_least_privilege() -> None:
    job = _workflow()["jobs"]["attest"]
    attest = next(s for s in job["steps"] if _uses(s, "actions/attest"))
    commands = "\n".join(str(s.get("run", "")) for s in job["steps"])

    assert job["needs"] == ["build", "publish"]
    assert job["if"] == "startsWith(github.ref, 'refs/tags/v')"
    assert job["permissions"] == {
        "contents": "read",
        "id-token": "write",
        "attestations": "write",
    }
    assert "environment" not in job
    assert re.fullmatch(r"actions/attest@[0-9a-f]{40}", attest["uses"])
    assert attest["with"] == {
        "subject-path": "dist/*-py3-none-any.whl",
        "predicate-type": "https://beadhive.ai/attestation/release-manifest/v1",
        "predicate-path": "release-manifest.json",
    }
    assert "scripts/release-manifest.py dist/*-py3-none-any.whl" in commands
    assert "gh release" not in commands
    assert "bundle-path" not in str(job)
    assert "secrets." not in commands


def test_attest_does_not_alter_pep740_publish() -> None:
    jobs = _workflow()["jobs"]

    assert "attest" not in jobs["publish"]["needs"]  # the manifest job runs after publish
    assert jobs["publish"]["permissions"] == {"id-token": "write"}


# ---- bh-lnjw6p: every artifact family, all or nothing, and a rehearsal mode ------------------

CARGO_TOML = ROOT / "Cargo.toml"

#: Every action release.yml uses, pinned to the commit its tag named when checked with
#: `git ls-remote https://github.com/<action> refs/tags/<tag> 'refs/tags/<tag>^{}'` (bh-lnjw6p,
#: 2026-12-03; annotated tags pinned to the peeled commit). Bump an action here and in the file.
PINNED_ACTIONS = {
    "actions/checkout": ("11bd71901bbe5b1630ceea73d27597364c9af683", "v4.2.2"),
    "astral-sh/setup-uv": ("08807647e7069bb48b6ef5acd8ec9567f424441b", "v8.1.0"),
    "actions/upload-artifact": ("ea165f8d65b6e75b540449e92b4886f43607fa02", "v4.6.2"),
    "actions/download-artifact": ("d3f86a106a0bac45b974a628896c90dbdf5c8093", "v4.3.0"),
    "pypa/gh-action-pypi-publish": ("dc37677b2e1c63e2034f94d8a5b11f265b73ba33", "v1.14.2"),
    "actions/attest": ("1e69f48acb82d1966a394da916b4c1698aa569d6", "v4.2.2"),
    "actions/create-github-app-token": ("fee1f7d63c2ff003460e3d139729b119787bc349", "v2.2.2"),
    "cachix/install-nix-action": ("3dc140bfc76c49fbd4dd958429132e3746bcb086", "v31.11.5"),
}

#: The jobs that build, check and smoke: they run in a rehearsal and may only read.
BUILD_FAMILY = (
    "build",
    "shim-build",
    "shim-global",
    "shim-smoke",
    "shim-bottles",
    "verify",
    "crate-dry-run",
)
#: The jobs that publish something; each must be downstream of the guarded `publish`.
PUBLISHING = ("github-release", "attest", "mcp-registry", "homebrew-tap", "latest")


def _needs(job: dict) -> list[str]:
    needs = job.get("needs", [])
    return [needs] if isinstance(needs, str) else list(needs)


def _upstream(jobs: dict, name: str) -> set[str]:
    seen: set[str] = set()
    todo = _needs(jobs[name])
    while todo:
        job = todo.pop()
        if job not in seen:
            seen.add(job)
            todo.extend(_needs(jobs[job]))
    return seen


def _commands(job: dict) -> str:
    return "\n".join(str(step.get("run", "")) for step in job["steps"])


def _step_index(job: dict, needle: str) -> int:
    return next(i for i, s in enumerate(job["steps"]) if needle in str(s.get("run", "")))


def _dist_config() -> dict:
    """cargo-dist's configuration: the root Cargo.toml's `[workspace.metadata.dist]`."""
    import tomllib

    return tomllib.loads(CARGO_TOML.read_text())["workspace"]["metadata"]["dist"]


def _targets() -> set[str]:
    from beadhive.release_artifacts import TARGETS

    return set(TARGETS)


def test_every_action_is_pinned_to_the_verified_commit_of_its_tag() -> None:
    uses = re.findall(r"^\s*(?:-\s+)?uses:\s*(\S+)(.*)$", WORKFLOW_PATH.read_text(), re.MULTILINE)
    assert uses
    for ref, comment in uses:
        action, _, sha = ref.partition("@")
        assert action in PINNED_ACTIONS, f"{action} is not in the verified pin table"
        pinned, tag = PINNED_ACTIONS[action]
        assert sha == pinned, f"{action}@{sha} is not the verified {tag} commit {pinned}"
        assert comment.strip() == f"# {tag}", f"{action} pin comment {comment!r} != # {tag}"


def test_the_shim_matrix_is_the_three_release_targets_on_native_runners() -> None:
    jobs = _workflow()["jobs"]
    builds = jobs["shim-build"]["strategy"]["matrix"]["include"]
    smokes = jobs["shim-smoke"]["strategy"]["matrix"]["include"]
    runners = {
        "x86_64-unknown-linux-gnu": "ubuntu-24.04",
        "aarch64-unknown-linux-gnu": "ubuntu-24.04-arm",
        "aarch64-apple-darwin": "macos-26",
    }
    assert set(runners) == _targets()
    for matrix in (builds, smokes):
        assert {row["target"]: row["runner"] for row in matrix} == runners
    assert set(_dist_config()["targets"]) == _targets()
    # ADR A2 / Decision 2: no Intel macOS, no Windows.
    text = WORKFLOW_PATH.read_text()
    assert "x86_64-apple-darwin" not in text
    assert "macos-15-intel" not in text
    assert "windows" not in text.lower()


def test_linux_targets_build_in_a_digest_pinned_manylinux_2_34_image() -> None:
    job = _workflow()["jobs"]["shim-build"]
    rows = {row["target"]: row for row in job["strategy"]["matrix"]["include"]}
    for target, arch in (
        ("x86_64-unknown-linux-gnu", "x86_64"),
        ("aarch64-unknown-linux-gnu", "aarch64"),
    ):
        row = rows[target]
        assert re.fullmatch(
            rf"quay\.io/pypa/manylinux_2_34_{arch}@sha256:[0-9a-f]{{64}}", row["image"]
        ), row["image"]
        assert row["platform_tag"] == f"manylinux_2_34_{arch}"
        assert row["dist_asset"] == f"cargo-dist-{arch}-unknown-linux-musl"
    mac = rows["aarch64-apple-darwin"]
    assert mac["image"] == ""
    assert mac["platform_tag"] == "macosx_11_0_arm64"
    assert job["env"]["MACOSX_DEPLOYMENT_TARGET"] == "11.0"
    build = job["steps"][_step_index(job, "dist build --artifacts=local")]["run"]
    assert 'scripts/manylinux-run.sh "$IMAGE" \\\n' in build
    assert '--target="$TARGET" --output-format=json' in build


def test_dist_is_build_only_and_installed_from_a_hash_pinned_release_asset() -> None:
    workflow = _workflow()
    version = _dist_config()["cargo-dist-version"]
    assert workflow["env"]["DIST_VERSION"] == f"v{version}"
    for name in ("shim-build", "shim-global"):
        job = workflow["jobs"][name]
        install = _commands(job)
        assert 'echo "${DIST_SHA256}  $RUNNER_TEMP/dist.tar.xz" | shasum -a 256 -c -' in install
        assert "releases/download/${DIST_VERSION}/${DIST_ASSET}.tar.xz" in install
    rows = workflow["jobs"]["shim-build"]["strategy"]["matrix"]["include"]
    shas = [row["dist_sha256"] for row in rows] + [
        workflow["jobs"]["shim-global"]["env"]["DIST_SHA256"]
    ]
    assert all(re.fullmatch(r"[0-9a-f]{64}", sha) for sha in shas)
    # ADR A6: never dist's generated workflow, never its host or publish steps.
    every = "\n".join(_commands(job) for job in workflow["jobs"].values())
    assert re.findall(r"\bdist (\w+)", every) == ["build"] * every.count("dist build")
    assert "dist build" in every
    assert "dist build --artifacts=global" in _commands(workflow["jobs"]["shim-global"])


def test_publish_needs_every_family_and_runs_only_for_a_release_tag() -> None:
    workflow = _workflow()
    jobs = workflow["jobs"]
    publish = jobs["publish"]

    assert set(_needs(publish)) == {
        "build",
        "shim-build",
        "shim-global",
        "shim-smoke",
        "shim-bottles",
        "attest-artifacts",
        "verify",
        "crate-dry-run",
    }
    assert publish["if"] == (
        "startsWith(github.ref, 'refs/tags/v') && "
        "(github.event_name == 'push' || !inputs.rehearsal)"
    )
    for name in PUBLISHING:
        assert "publish" in _upstream(jobs, name), f"{name} could run without publish"
        assert jobs[name]["if"] == "startsWith(github.ref, 'refs/tags/v')"


def test_a_rehearsal_builds_everything_and_has_no_way_to_publish() -> None:
    workflow = _workflow()
    # ruamel's safe loader keeps YAML 1.2's `on` as a string key.
    triggers = workflow["on"]
    assert triggers["push"]["tags"] == ["v*"]
    assert triggers["push"]["branches"] == ["release-rehearsal/**"]
    rehearsal = triggers["workflow_dispatch"]["inputs"]["rehearsal"]
    assert rehearsal["type"] == "boolean"
    assert rehearsal["default"] is True
    jobs = workflow["jobs"]
    for name in (*BUILD_FAMILY, "attest-artifacts"):
        job = jobs[name]
        assert "if" not in job, f"{name} must run in a rehearsal too"
        assert "publish" not in _upstream(jobs, name)
        assert "environment" not in job
        assert "write" != job["permissions"].get("contents")
        commands = _commands(job)
        assert "secrets." not in str(job)
        assert "gh release" not in commands
        assert not any(_uses(step, "pypa/gh-action-pypi-publish") for step in job["steps"])


def test_every_job_states_least_privilege_permissions() -> None:
    jobs = _workflow()["jobs"]
    for name in BUILD_FAMILY:
        assert jobs[name]["permissions"] == {"contents": "read"}, name
    for name, job in jobs.items():
        perms = job.get("permissions")
        assert isinstance(perms, dict), f"{name} inherits instead of stating its permissions"
        if perms.get("id-token") == "write":
            assert name in {"attest-artifacts", "publish", "attest", "mcp-registry"}, name
        if perms.get("attestations") == "write":
            assert name in {"attest-artifacts", "attest"}, name
        if perms.get("contents") == "write":
            assert name in {"github-release", "latest"}, name


def test_versions_are_checked_before_anything_is_built() -> None:
    build = _workflow()["jobs"]["build"]
    mcp = _step_index(build, "scripts/sync-mcp-version.py --check")
    shim = _step_index(build, "scripts/sync-shim-version.py --check")
    built = _step_index(build, "uv build")
    assert mcp < built and shim < built
    assert 'sync-shim-version.py --check --tag "$RELEASE_TAG"' in build["steps"][shim]["run"]


def test_each_runner_repacks_checks_and_smokes_its_platform_wheel() -> None:
    job = _workflow()["jobs"]["shim-build"]
    commands = _commands(job)
    assert '--target "$TARGET" --platform-tag "$PLATFORM_TAG" --out wheels' in commands
    repack = _step_index(job, "scripts/platform-wheel.py")
    audit = _step_index(job, "auditwheel show")
    twine = _step_index(job, "twine check --strict")
    smoke = _step_index(job, "scripts/wheel-smoke.py")
    upload = next(i for i, s in enumerate(job["steps"]) if _uses(s, "actions/upload-artifact"))
    assert repack < audit < twine < smoke < upload
    assert job["steps"][audit]["if"] == "matrix.image != ''"
    assert (
        'scripts/release-assets.py auditwheel --tag "$PLATFORM_TAG"' in job["steps"][audit]["run"]
    )
    # The binary that goes into the wheel is the one the archive ships.
    assert 'tar -xf "target/distrib/beadhive-${TARGET}.tar.xz"' in commands


def test_the_standalone_smoke_uses_the_installer_a_path_uv_and_the_just_built_wheels() -> None:
    job = _workflow()["jobs"]["shim-smoke"]
    commands = _commands(job)
    assert "sh serve/beadhive-installer.sh" in commands
    assert "BEADHIVE_DOWNLOAD_URL=http://127.0.0.1:8765" in commands
    assert "env -i PATH=/usr/bin:/bin" in commands  # no inherited CARGO_HOME / BEADHIVE_*
    # Operator decision 2026-12-03: the standalone bh lives in ~/.beadhive/bin.
    assert 'bh="$home/.beadhive/bin/bh"' in commands
    assert _dist_config()["install-path"] == "~/.beadhive/bin"
    assert "if have < (0, 12, 1):" in commands
    assert 'UV_FIND_LINKS="$PWD/wheels"' in commands
    assert 'run "$bh" --version' in commands
    assert 'run "$bh" config path' in commands
    assert "installed_release()" in commands
    assert '"$installed" != "$built"' in commands


def test_every_artifact_is_attested_then_verified_in_the_workflow() -> None:
    jobs = _workflow()["jobs"]
    attest = jobs["attest-artifacts"]
    signed = next(s for s in attest["steps"] if _uses(s, "actions/attest"))
    assert _step_index(attest, "release-assets.py check") < attest["steps"].index(signed)
    # The bottles are release artifacts too: received, checked, attested (`*.tar.gz`), verified.
    assert "shim-bottles" in _needs(attest)
    for job in (attest, jobs["verify"]):
        received = next(s for s in job["steps"] if _uses(s, "actions/download-artifact"))
        assert received["with"]["pattern"] == (
            "{python-distributions,platform-wheel-*,shim-archive-*,shim-global,shim-bottles}"
        )
    assert signed["with"] == {
        "subject-path": (
            "release/*.whl\nrelease/*.tar.gz\nrelease/*.tar.xz\n"
            "release/beadhive-installer.sh\nrelease/sha256.sum\n"
        )
    }
    verify = jobs["verify"]
    commands = _commands(verify)
    assert _needs(verify) == ["attest-artifacts"]
    assert "gh attestation verify" in commands
    assert '--signer-workflow "$GITHUB_REPOSITORY/.github/workflows/release.yml"' in commands
    # A rehearsal's attestations never verify as a release's, nor the reverse.
    assert '--source-ref "$GITHUB_REF"' in commands
    assert 'release-assets.py check --version "$version" --paths release' in commands
    assert 'exit "$fail"' in commands


def test_the_installer_must_pin_every_archive_and_the_release_carries_them() -> None:
    jobs = _workflow()["jobs"]
    pinned = _commands(jobs["shim-global"])
    loop = re.search(r"for target in ([^;]+); do", pinned)
    assert loop is not None and set(loop.group(1).split()) == _targets()
    assert "target/distrib/beadhive-installer.sh" in pinned
    release = jobs["github-release"]
    commands = _commands(release)
    assert _needs(release) == ["publish"]
    assert (
        "files=(assets/beadhive-*.tar.xz assets/beadhive-installer.sh assets/sha256.sum\n"
        "  assets/beadhive-*.bottle.tar.gz)" in commands
    )
    assert "if (( ${#files[@]} != 8 )); then" in commands
    received = next(s for s in release["steps"] if _uses(s, "actions/download-artifact"))
    assert received["with"]["pattern"] == "{shim-archive-*,shim-global,shim-bottles}"
    assert "--verify-tag" in commands
    assert "(cd assets && sha256sum -c sha256.sum)" in commands
    assert "--source-ref refs/tags/${{ github.ref_name }}" in release["env"]["NOTES"]
    # sha256.sum names only what the release uploads: no source tarball.
    assert _dist_config()["source-tarball"] is False
    assert "(cd target/distrib && sha256sum -c sha256.sum)" in pinned
    assert "beadhive-*.tar.xz) entries=$((entries + 1)) ;;" in pinned


def test_dist_builds_bh_alone_not_the_whole_workspace() -> None:
    """The publish=false bd-api-v0-client-gen tool shares the workspace; a `--workspace` build
    would unify its dependency features into the shipped `bh` (bh-euz8ao). `precise-builds`
    makes `dist build` compile each released package with `-p` instead."""
    assert _dist_config()["precise-builds"] is True


def test_the_release_archives_are_built_with_the_pinned_uv_download() -> None:
    """bh-8l975m: a standalone `bh` needs no preinstalled uv. The feature rides on the crate's
    own `[package.metadata.dist]` (not the workspace's), so a plain cargo build stays without it,
    and `precise-builds` keeps it from leaking into any other package."""
    import tomllib

    crate = tomllib.loads((ROOT / "crates" / "beadhive" / "Cargo.toml").read_text())
    assert crate["package"]["metadata"]["dist"]["features"] == ["uv-download"]
    assert "uv-download" in crate["features"]
    assert "uv-download" not in crate["features"].get("default", [])
    assert "features" not in _dist_config()


def test_manylinux_run_refuses_an_image_not_pinned_by_digest() -> None:
    import subprocess

    out = subprocess.run(
        ["bash", str(ROOT / "scripts" / "manylinux-run.sh"), "quay.io/x:latest", "true"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert out.returncode == 2
    assert "pin the image by digest" in out.stderr


def test_rustup_is_never_piped_from_the_network_and_images_name_their_dated_tag() -> None:
    text = WORKFLOW_PATH.read_text()
    assert "sh.rustup.rs" not in text
    jobs = _workflow()["jobs"]
    for name in ("shim-build", "shim-global", "crate-dry-run"):
        toolchain = next(s for s in jobs[name]["steps"] if s.get("name") == "Toolchain")["run"]
        assert "command -v rustup >/dev/null || {" in toolchain
        assert "exit 1; }" in toolchain
    pins = re.findall(r"# pypa tag (\S+) .*\n\s+image: (\S+)", text)
    assert [image.split("@")[0] for _, image in pins] == [
        "quay.io/pypa/manylinux_2_34_x86_64",
        "quay.io/pypa/manylinux_2_34_aarch64",
    ]
    assert all(re.fullmatch(r"\d{4}\.\d{2}\.\d{2}-\d+", tag) for tag, _ in pins)


def _archive_bytes(target: str) -> bytes:
    return f"archive for {target}\n".encode()


def _run_global_checksum_step(root: Path, sums: str):
    """Run shim-global's checksum step, extracted from the YAML, in *root* with fixture files:
    the three archives, their `.sha256` sidecars, an installer pinning each, and *sums* as
    sha256.sum (bh-lnjw6p rehearsal 1: string greps alone missed dist's trailing empty line)."""
    import hashlib
    import subprocess

    job = _workflow()["jobs"]["shim-global"]
    step = next(s for s in job["steps"] if "Require the installer" in str(s.get("name", "")))
    distrib = root / "target" / "distrib"
    distrib.mkdir(parents=True)
    pins = []
    for target in sorted(_targets()):
        name = f"beadhive-{target}.tar.xz"
        data = _archive_bytes(target)
        digest = hashlib.sha256(data).hexdigest()
        (distrib / name).write_bytes(data)
        (distrib / f"{name}.sha256").write_text(f"{digest}  {name}\n")
        pins.append(digest)
    (distrib / "beadhive-installer.sh").write_text("\n".join(pins) + "\n")
    (distrib / "sha256.sum").write_text(sums)
    return subprocess.run(
        ["bash", "-e", "-c", step["run"]],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )


def _dist_sums(root: Path, *, skip: str = "", extra: str = "") -> str:
    """sha256.sum as dist 0.34 writes it: `<sha>  <name>` per archive, then an EMPTY line."""
    import hashlib

    lines = [
        f"{hashlib.sha256(_archive_bytes(t)).hexdigest()}  beadhive-{t}.tar.xz"
        for t in sorted(_targets())
        if t != skip
    ]
    if extra:
        lines.append(extra)
    return "\n".join(lines) + "\n\n"


@pytest.mark.skipif(shutil.which("sha256sum") is None, reason="needs coreutils sha256sum")
def test_the_checksum_step_accepts_dist_output_and_refuses_strays_and_gaps(
    tmp_path: Path,
) -> None:
    ok = _run_global_checksum_step(tmp_path / "ok", _dist_sums(tmp_path))
    assert ok.returncode == 0, ok.stderr
    stray = _run_global_checksum_step(
        tmp_path / "stray", _dist_sums(tmp_path, extra=f"{'0' * 64}  source.tar.gz")
    )
    assert stray.returncode == 1
    assert "sha256.sum lists source.tar.gz, which the release does not upload" in stray.stderr
    gap = _run_global_checksum_step(
        tmp_path / "gap", _dist_sums(tmp_path, skip="aarch64-apple-darwin")
    )
    assert gap.returncode == 1
    assert "sha256.sum does not list beadhive-aarch64-apple-darwin.tar.xz" in gap.stderr


def test_the_crates_io_dry_run_is_literal_tokenless_and_never_publishes() -> None:
    job = _workflow()["jobs"]["crate-dry-run"]
    assert job["permissions"] == {"contents": "read"}
    assert "environment" not in job
    assert "if" not in job
    text = str(job)
    assert "secrets." not in text
    assert "CARGO_REGISTRY_TOKEN" not in text
    assert "id-token" not in text
    commands = _commands(job)
    publishes = [line for line in commands.splitlines() if re.search(r"cargo\s+publish", line)]
    assert publishes == ["cargo publish --dry-run -p beadhive --locked --allow-dirty"]
    # the guarded patch: fail if the line is absent, patch, fail if it did not apply
    patch = next(s for s in job["steps"] if "sed -i" in str(s.get("run", "")))["run"]
    assert patch.index("grep -qx 'publish = false'") < patch.index("sed -i")
    assert "exit 1" in patch.split("sed -i")[0]
    assert "exit 1" in patch.split("sed -i")[1]
    assert _step_index(job, "sed -i") < _step_index(job, "cargo publish")
    assert _step_index(job, "sync-crate-vendor.py --check") < _step_index(job, "sed -i")
    # the repo manifest itself still refuses publication
    assert "publish = false" in (ROOT / "crates" / "beadhive" / "Cargo.toml").read_text()


# --- Homebrew bottles and the tap dispatch (bh-3tjsnq) -----------------------------------------


def test_the_bottles_are_repacked_from_the_archives_on_one_runner_and_transferred() -> None:
    job = _workflow()["jobs"]["shim-bottles"]
    assert _needs(job) == ["shim-build", "shim-global"]
    assert job["runs-on"] == "ubuntu-24.04"
    commands = _commands(job)
    loop = re.search(r"for target in ([^;]+); do", commands)
    assert loop is not None and set(loop.group(1).split()) == _targets()
    assert 'scripts/brew-bottle.py bottle --archive "distrib/beadhive-${target}.tar.xz"' in commands
    assert "--checksums distrib/sha256.sum bottles/*.bottle.json > bottles/formula-data.json" in (
        commands
    )
    assert 'release="https://github.com/${GITHUB_REPOSITORY}/releases/download/v${version}"' in (
        commands
    )
    upload = next(s for s in job["steps"] if _uses(s, "actions/upload-artifact"))
    assert upload["with"]["name"] == "shim-bottles"
    assert upload["with"]["path"] == "bottles/*.bottle.tar.gz\nbottles/formula-data.json\n"
    assert upload["with"]["if-no-files-found"] == "error"


def test_the_tap_dispatch_carries_the_formula_data_after_the_github_release() -> None:
    job = _workflow()["jobs"]["homebrew-tap"]
    assert job["permissions"] == {"contents": "read"}
    received = next(s for s in job["steps"] if _uses(s, "actions/download-artifact"))
    assert received["with"] == {"name": "shim-bottles", "path": "bottles"}
    built = _step_index(job, '"event_type": "beadhive-release"')
    sent = _step_index(job, "gh api repos/beadhive/homebrew-tap/dispatches")
    minted = next(
        i for i, s in enumerate(job["steps"]) if _uses(s, "actions/create-github-app-token")
    )
    assert built < minted < sent
    dispatch = job["steps"][sent]
    assert dispatch["run"] == (
        'gh api repos/beadhive/homebrew-tap/dispatches --input "$RUNNER_TEMP/dispatch.json"'
    )
    assert dispatch["env"] == {"GH_TOKEN": "${{ steps.app-token.outputs.token }}"}
    # The app-token pattern: secrets only in the mint step, narrowed to the tap's contents.
    token = job["steps"][minted]["with"]
    assert token["repositories"] == "homebrew-tap"
    assert token["permission-contents"] == "write"
    for i, step in enumerate(job["steps"]):
        if i != minted:
            assert "secrets." not in str(step)
    # The payload never enters the script text: it is read from the artifact's file.
    assert "client_payload[" not in _commands(job)
    assert "${{" not in job["steps"][built]["run"]


def _fake_archive(path: Path, target: str) -> None:
    import io
    import struct
    import tarfile

    binary = (
        b"\xcf\xfa\xed\xfe" + struct.pack("<I", 0x0100000C)
        if target.endswith("apple-darwin")
        else b"\x7fELF\x02\x01\x01"
        + b"\x00" * 11
        + struct.pack("<H", 62 if target.startswith("x86_64") else 183)
    ) + b"\x00" * 64
    top = f"beadhive-{target}"
    with tarfile.open(path, "w:xz") as tar:
        for name, data, mode in ((f"{top}/bh", binary, 0o755), (f"{top}/LICENSE", b"MIT\n", 0o644)):
            info = tarfile.TarInfo(name)
            info.size, info.mode, info.mtime = len(data), mode, 1_796_286_154
            tar.addfile(info, io.BytesIO(data))


def _run_bottles_then_dispatch(root: Path, tag: str):
    """Run shim-bottles' repack step, then homebrew-tap's dispatch-building step, extracted from
    the YAML, on synthetic archives: the formula data the tap receives is what the bottles were
    made from."""
    import hashlib
    import os
    import subprocess

    jobs = _workflow()["jobs"]
    repack = next(s for s in jobs["shim-bottles"]["steps"] if "brew-bottle.py" in str(s.get("run")))
    build = jobs["homebrew-tap"]["steps"][_step_index(jobs["homebrew-tap"], "beadhive-release")]
    (root / "scripts").mkdir(parents=True)
    shutil.copy(ROOT / "scripts" / "brew-bottle.py", root / "scripts" / "brew-bottle.py")
    (root / "pyproject.toml").write_text('[project]\nversion = "0.43.0"\n')
    distrib = root / "distrib"
    distrib.mkdir()
    sums = []
    for target in sorted(_targets()):
        archive = distrib / f"beadhive-{target}.tar.xz"
        _fake_archive(archive, target)
        sums.append(f"{hashlib.sha256(archive.read_bytes()).hexdigest()}  {archive.name}")
    (distrib / "sha256.sum").write_text("\n".join(sums) + "\n\n")
    env = {**os.environ, "GITHUB_REPOSITORY": "beadhive/beadhive", "RUNNER_TEMP": str(root)}
    first = subprocess.run(
        ["bash", "-e", "-c", repack["run"]], cwd=root, env=env, capture_output=True, text=True
    )
    assert first.returncode == 0, first.stderr
    return subprocess.run(
        ["bash", "-e", "-c", build["run"]],
        cwd=root,
        env={**env, "VERSION": tag},
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
def test_the_dispatch_is_the_bottles_formula_data_for_this_tag(tmp_path: Path) -> None:
    import json

    sent = _run_bottles_then_dispatch(tmp_path / "ok", "v0.43.0")
    assert sent.returncode == 0, sent.stderr
    dispatch = json.loads((tmp_path / "ok" / "dispatch.json").read_text())
    assert dispatch["event_type"] == "beadhive-release"
    data = dispatch["client_payload"]
    release = "https://github.com/beadhive/beadhive/releases/download/v0.43.0"
    assert data["version"] == "0.43.0"
    assert data["root_url"] == release
    assert data["checksums"]["url"] == f"{release}/sha256.sum"
    bottles = tmp_path / "ok" / "bottles"
    for tag, sha in data["bottles"].items():
        made = bottles / f"beadhive-0.43.0.{tag}.bottle.tar.gz"
        assert _sha256_of(made) == sha
    assert set(data["archives"]) == _targets()
    # repository_dispatch allows at most 10 top-level client_payload properties
    assert len(data) <= 10

    wrong = _run_bottles_then_dispatch(tmp_path / "wrong", "v0.43.1")
    assert wrong.returncode == 1
    assert "formula data is for 0.43.0, the tag is 0.43.1" in wrong.stderr
    assert not (tmp_path / "wrong" / "dispatch.json").exists()


def _sha256_of(path: Path) -> str:
    import hashlib

    return hashlib.sha256(path.read_bytes()).hexdigest()
