"""The phase-2 workflow's shape (bh-rvl3a7): dispatch on main, two checkouts, isolated signing.

No network and no GitHub: the workflow and the setup action are checked as data.  The real proof
of the two-checkout isolation is the push-trigger twin run recorded on the bead (GH1 runbook,
``docs/runbooks/gh1-validate-dispatch.md``); this pins the shape that proof ran.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from beadhive.modules.work.application.remote_backend_gh import DISPATCH_PURPOSES
from beadhive.modules.work.contracts.remote_backend import (
    RemoteVerdict,
    RunRef,
    reconcile_shards,
    verdict_identity_problem,
)
from beadhive.modules.work.domain.remote_validation import (
    KeyRequest,
    parse_artifact_name,
    validate_ref_name,
)
from beadhive.modules.work.domain.validator_digest import is_workflow_path, validator_paths

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW_PATH = ".github/workflows/validate-dispatch.yml"
WORKFLOW = ROOT / WORKFLOW_PATH
ACTION = ROOT / ".github" / "actions" / "validate-setup" / "action.yml"
TOOLING = "${{ github.workflow_sha }}"
CANDIDATE = "${{ needs.plan.outputs.commit }}"
SIGNING = {"contents": "read", "id-token": "write", "attestations": "write"}
#: The jobs that run the setup's full profile also read the main-built git artifact (bh-atzrge).
READS_GIT_ARTIFACT = {"contents": "read", "actions": "read"}
PINNED = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_./-]+@[0-9a-f]{40}")

reads_workflow = pytest.mark.reads_repo(
    paths=[WORKFLOW_PATH, ".github/actions/validate-setup/action.yml"]
)


def _workflow() -> dict:
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


def _steps(document: dict):
    for name, job in document["jobs"].items():
        for step in job["steps"]:
            yield name, step


@reads_workflow
def test_dispatch_only_with_the_candidate_and_a_sign_flag_defaulting_to_false():
    triggers = _workflow()[True]  # YAML 1.1 reads the key `on` as True
    assert set(triggers) == {"workflow_dispatch"}  # never push, never a PR
    inputs = triggers["workflow_dispatch"]["inputs"]
    assert set(inputs) == {
        "sha",
        "wrapper",
        "bead",
        "corr",
        "backend",
        "sign",
        "purpose",
        "seed_identity",
        "seed_trusted_root_sha256",
    }
    for name in ("seed_identity", "seed_trusted_root_sha256"):  # empty: no seed (LC.5)
        assert inputs[name] == {
            "description": inputs[name]["description"],
            "required": False,
            "default": "",
            "type": "string",
        }
    assert inputs["purpose"] == {
        "description": inputs["purpose"]["description"],
        "required": False,
        "default": "gate",
        "type": "choice",
        "options": list(DISPATCH_PURPOSES),
    }
    assert inputs["sign"] == {
        "description": inputs["sign"]["description"],
        "required": False,
        "default": False,
        "type": "boolean",
    }
    for name in ("sha", "wrapper", "bead", "corr"):
        assert inputs[name]["required"] is True and inputs[name]["type"] == "string"


@reads_workflow
def test_only_the_signing_job_can_mint_an_oidc_token_or_write_attestations():
    document = _workflow()
    assert document["permissions"] == {"contents": "read"}
    with_permissions = {
        name: job["permissions"] for name, job in document["jobs"].items() if "permissions" in job
    }
    # The full-profile setup jobs add `actions: read` (the main-built git, bh-atzrge); the legs
    # also read the seed's attestation (bh-envkyx).  Reads only, never a write, so the signer
    # stays the only job that can mint a token or write anything.
    reads = {name: READS_GIT_ARTIFACT for name in ("shard", "shard-unfenced")}
    reads["leg"] = READS_GIT_ARTIFACT | {"attestations": "read"}
    assert with_permissions == {"attest": SIGNING} | reads
    for name, grants in with_permissions.items():
        if name != "attest":
            assert set(grants.values()) == {"read"}, name
    text = WORKFLOW.read_text(encoding="utf-8")
    for grant in ("id-token: write", "attestations: write"):  # comments aside
        assert len(re.findall(rf"^\s+{grant}$", text, flags=re.MULTILINE)) == 1


@reads_workflow
def test_every_action_is_pinned_by_commit_sha():
    text = WORKFLOW.read_text(encoding="utf-8") + ACTION.read_text(encoding="utf-8")
    uses = re.findall(r"^\s*(?:-\s+)?uses:\s*(\S+)", text, flags=re.MULTILINE)
    assert uses
    for action in uses:
        assert action == "./tooling/.github/actions/validate-setup" or PINNED.fullmatch(action), (
            action
        )


@reads_workflow
def test_every_job_runs_the_validator_from_its_own_commit_and_tests_the_candidate_apart():
    document = _workflow()
    for name, job in document["jobs"].items():
        checkouts = [
            s for s in job["steps"] if str(s.get("uses", "")).startswith("actions/checkout@")
        ]
        assert checkouts[0]["with"]["ref"] == TOOLING, name
        assert checkouts[0]["with"]["path"] == "tooling", name
        for step in checkouts:
            assert step["with"]["persist-credentials"] is False
            assert step["with"]["path"] in ("tooling", "candidate")  # never the workspace root
            if step["with"]["path"] == "candidate":
                assert step["with"]["ref"] == CANDIDATE, name
        candidate = [s for s in checkouts if s["with"]["path"] == "candidate"]
        assert bool(candidate) == (name in ("shard", "shard-unfenced", "collect", "leg")), name
    # The setup action comes from the validator's checkout, never the candidate's; the collect
    # job's is the slim `collect` profile (bh-kw7p2o), every shard's the full default.
    setups = [(n, s) for n, s in _steps(document) if "validate-setup" in str(s.get("uses", ""))]
    common = {"key": "${{ matrix.key }}", "tooling": "tooling", "candidate": "candidate"}
    assert sorted(name for name, _ in setups) == ["collect", "leg", "shard", "shard-unfenced"]
    for name, step in setups:
        assert step["uses"] == "./tooling/.github/actions/validate-setup"
        profile = {"profile": "collect"} if name == "collect" else {}
        assert step["with"] == common | profile, name


@reads_workflow
def test_every_script_and_module_runs_from_the_tooling_path():
    for name, step in _steps(_workflow()):
        script = step.get("run", "")
        for line in script.splitlines():
            if line.lstrip().startswith("python3") and "validate_runner.py" in line:
                assert re.search(r"(\$GITHUB_WORKSPACE/)?tooling/scripts/validate_runner\.py", line)
        if " -m beadhive." in script.replace("\\\n", " ").replace("  ", " "):
            assert 'PYTHONPATH="$GITHUB_WORKSPACE/tooling/src" python3 -P' in script, (name, script)
        if step.get("working-directory") == "candidate":
            assert "tooling/scripts/" in script  # the candidate's tree runs only as the subject


@reads_workflow
def test_the_signing_job_never_checks_out_or_runs_the_candidate_and_signs_only_on_request():
    attest = _workflow()["jobs"]["attest"]
    assert attest["needs"] == [
        "plan",
        "shard",
        "shard-unfenced",
        "collect",
        "partition",
        "legs-verdict",
    ]
    text = yaml.safe_dump(attest)
    assert "validate-setup" not in text and "validate_runner" not in text
    assert "actions/cache" not in text
    sign = [s for s in attest["steps"] if str(s.get("uses", "")).startswith("actions/attest-")]
    assert len(sign) == 1
    assert sign[0]["if"] == "${{ inputs.sign }}"
    assert sign[0]["uses"].startswith(
        "actions/attest-build-provenance@4d101475d8b20a2381f78447822ac1eab6504dd8"
    )
    assert sign[0]["with"]["subject-path"].endswith("/attestation/attestation-*.json")
    writes = [
        s for s in attest["steps"] if "remote_attestation_writer attestation" in s.get("run", "")
    ]
    assert len(writes) == 1


@reads_workflow
def test_run_blocks_never_interpolate_contexts_and_use_no_secrets():
    text = WORKFLOW.read_text(encoding="utf-8") + ACTION.read_text(encoding="utf-8")
    assert not re.search(r"\$\{\{\s*secrets\b", text)
    assert "GITHUB_TOKEN" not in text and "self-hosted" not in text
    # Phase 2 runs cold until a signed seed manifest exists: the only cache is the legs' opt-in
    # compile cache, restore only, which never counts
    # (test_the_legs_compile_cache_is_opt_in_exact_and_advisory).
    cached = [
        name
        for name, step in _steps(_workflow())
        if str(step.get("uses", "")).startswith("actions/cache")
    ]
    assert cached == ["leg"]
    assert "actions/cache" not in ACTION.read_text(encoding="utf-8")
    for _, step in _steps(_workflow()):
        assert "${{" not in step.get("run", "")  # inputs reach scripts through env: only
    for job in _workflow()["jobs"].values():
        assert job["runs-on"] == "ubuntu-24.04"


@reads_workflow
def test_the_plan_job_fetches_objects_only_and_checks_the_inputs_with_the_validator():
    plan = _workflow()["jobs"]["plan"]
    checkouts = [s for s in plan["steps"] if str(s.get("uses", "")).startswith("actions/checkout@")]
    assert [s["with"]["ref"] for s in checkouts] == [TOOLING]
    script = next(s["run"] for s in plan["steps"] if s.get("id") == "plan")
    assert "fetch --quiet --no-tags --depth=2 origin" in script
    assert "remote_attestation_writer dispatch-plan" in script
    env = next(s["env"] for s in plan["steps"] if s.get("id") == "plan")
    assert env == {
        "WRAPPER": "${{ inputs.wrapper }}",
        "SHA": "${{ inputs.sha }}",
        "BEAD": "${{ inputs.bead }}",
        "CORR": "${{ inputs.corr }}",
        "BACKEND": "${{ inputs.backend }}",
    }


def _writer(job: str) -> dict:
    """The job's one step that writes a document with the validator's remote_validation CLI."""
    steps = _workflow()["jobs"][job]["steps"]
    (write,) = [s for s in steps if "bootstrap.remote_validation" in s.get("run", "")]
    return write


@reads_workflow
@pytest.mark.parametrize("job", ["shard", "partition"])
def test_every_verdict_and_collect_document_names_the_dispatched_backend(job):
    """bh-gbbdbz: the v1 documents name the routing entry, not the default ``gh-actions``."""
    write = _writer(job)
    assert write["env"]["BACKEND"] == "${{ needs.plan.outputs.backend }}"
    assert '--backend "$BACKEND"' in write["run"]
    if job == "shard":
        assert '--producer-backend "$BACKEND"' in write["run"]
    assert "BH_PRODUCER_BACKEND" not in WORKFLOW.read_text(encoding="utf-8")


def _group(document: dict, inputs: dict) -> str:
    """The run's concurrency group for ``inputs`` (the input defaults filled in, as GitHub does)."""
    declared = document[True]["workflow_dispatch"]["inputs"]
    values = {name: spec.get("default") for name, spec in declared.items()} | inputs
    return re.sub(
        r"\$\{\{\s*inputs\.([a-z]+)\s*\}\}",
        lambda found: str(values[found.group(1)]),
        document["concurrency"]["group"],
    )


@reads_workflow
def test_a_gate_and_a_shadow_of_one_bead_never_share_a_concurrency_group():
    """bh-gbbdbz: ``cancel-in-progress`` only supersedes a newer dispatch of the same bead,
    entry and purpose; a gate run and a shadow of one bead, or one bead's gate runs on two
    entries, are in different groups.  The client sends ``purpose`` only for a shadow."""
    from beadhive.modules.work.application.remote_backend_gh import dispatch_inputs

    document = _workflow()
    assert document["concurrency"]["cancel-in-progress"] is True
    ref = RunRef(
        backend="gh-m",
        repository="example/example",
        ref=validate_ref_name("bh-x", "b" * 40),
        head_sha="c" * 40,
        commit="b" * 40,
        tree="a" * 40,
        bead="bh-x",
    )
    corr = "0f8fad5b-d9cb-469f-a165-70867728950e"

    def sent(backend: str, purpose: str) -> str:
        inputs = dispatch_inputs(ref, corr=corr, backend=backend, sign=False, purpose=purpose)
        return _group(document, inputs)

    gate, shadow = sent("gh-m", "gate"), sent("gh-m", "shadow")
    assert gate != shadow
    assert sent("gh-m", "gate") == gate  # a newer gate dispatch still supersedes the older
    assert sent("gh-other", "gate") != gate  # another entry's gate run of the bead
    assert "bh-x" in gate and "gh-m" in gate


_JUNIT = (
    '<?xml version="1.0" encoding="utf-8"?>\n'
    '<testsuites><testsuite name="pytest" tests="1">'
    '<testcase classname="planted" name="shard{index}"/>'
    "</testsuite></testsuites>\n"
)
_RUN = {"GITHUB_REPOSITORY": "example/example", "GITHUB_RUN_ID": "77", "GITHUB_RUN_ATTEMPT": "1"}


def _run_step(step: dict, env: dict, workspace: Path, job_env: dict | None = None) -> None:
    """Run one ``run:`` block as the runner would (bash -e, from the workspace root) with the
    step's own ``env:`` names, each set from ``env`` (every name must be given), plus what an
    earlier step of the job exported (``job_env``, the ``$GITHUB_ENV`` lines)."""
    assert set(step["env"]) == set(env), "the step's env: names changed"
    shim = workspace.parent / "bin"
    shim.mkdir(exist_ok=True)
    python3 = shim / "python3"
    python3.write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n', encoding="utf-8")
    python3.chmod(0o755)
    base = {
        **{name: str(value) for name, value in _workflow()["env"].items()},  # workflow env:
        "PATH": f"{shim}{os.pathsep}{os.environ['PATH']}",
        "HOME": str(workspace.parent),
        "GITHUB_WORKSPACE": str(workspace),
        "RUNNER_TEMP": str(workspace.parent / "runner"),
        **_RUN,
    }
    result = subprocess.run(
        ["bash", "-e", "-c", step["run"]],
        cwd=workspace,
        env=base | (job_env or {}) | env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr[-2000:]


@pytest.mark.reads_repo(paths=[WORKFLOW_PATH, "src/beadhive/**"])  # the steps import src
@pytest.mark.parametrize("backend", ["gh-fast", "gh-actions"])
def test_a_non_default_entry_name_passes_the_identity_check_end_to_end(tmp_path, backend):
    """bh-gbbdbz acceptance row 1: the shard's verdict step and the partition job's collect
    document step, run as written (the validator from ``tooling/src``, the candidate measured in
    ``candidate/``) for an entry named ``backend``, write documents that pass the client's
    identity check and reconcile for a run of that entry -- the checks the routed backend's
    fetch applies."""
    workspace = tmp_path / "ws"
    candidate = workspace / "candidate"
    candidate.mkdir(parents=True)
    (workspace / "tooling").mkdir()
    (workspace / "tooling" / "src").symlink_to(ROOT / "src")
    git = ["git", "-C", str(candidate), "-c", "user.name=planted", "-c", "user.email=p@example"]
    subprocess.run([*git, "init", "-q"], check=True)
    (candidate / "a.txt").write_text("a\n")
    subprocess.run([*git, "add", "a.txt"], check=True)
    subprocess.run([*git, "commit", "-q", "--no-gpg-sign", "-m", "feat: c"], check=True)

    def rev(spec: str) -> str:
        return subprocess.run(
            [*git, "rev-parse", spec], check=True, capture_output=True, text=True
        ).stdout.strip()

    commit, tree = rev("HEAD"), rev("HEAD^{tree}")
    work = tmp_path / "runner" / "bh-validate"
    work.mkdir(parents=True)
    request = {
        "schema": 1,
        "tree": tree,
        "commit": commit,
        "bead": "bh-x",
        "requester": "planted",
        "keys": [{"key": "stateful", "shards": 2}],
        "max_parallel": 3,
    }
    (work / "request.json").write_text(json.dumps(request), encoding="utf-8")
    for index in (1, 2):
        reports = tmp_path / f"reports-{index}"
        reports.mkdir()
        (reports / "pytest-stateful.xml").write_text(_JUNIT.format(index=index))
        shard_env = {
            "KEY": "stateful",
            "INDEX": str(index),
            "COUNT": "2",
            "BACKEND": backend,
            "RC": "0",
            "WALL": "1",
            "JUNIT_EXPECTED": "true",
        }
        _run_step(_writer("shard"), shard_env, workspace, {"BH_TEST_REPORT_DIR": str(reports)})
    collect_env = {
        "KEY": "stateful",
        "COUNT": "2",
        "BACKEND": backend,
        "TREE": tree,
        "COMMIT": commit,
        "PARTITIONED": "true",
        "SELECTED": "2",
        "DESELECTED": "0",
    }
    _run_step(_writer("partition"), collect_env, workspace)

    ref = RunRef(
        backend=backend,
        repository="example/example",
        ref=validate_ref_name("bh-x", commit),
        head_sha="c" * 40,
        commit=commit,
        tree=tree,
        bead="bh-x",
    ).with_run(77, 1)
    verdicts = []
    for path in sorted((work / "verdict").glob("verdict-stateful-*-of-2.json")):
        body = json.loads(path.read_text(encoding="utf-8"))
        assert verdict_identity_problem(ref, body) is None
        verdicts.append(RemoteVerdict(shard=parse_artifact_name(path.stem), verdict=body))
    assert len(verdicts) == 2
    for path in (work / "verdict").glob("verdict-v2-*.json"):
        assert json.loads(path.read_text(encoding="utf-8"))["producer"]["backend"] == backend
    collect = json.loads((work / "collect" / "collect-stateful-of-2.json").read_text())
    assert reconcile_shards(ref, KeyRequest("stateful", 2), collect, verdicts) == ()


@reads_workflow
def test_the_shard_and_collect_matrices_are_the_contracts():
    document = _workflow()
    for job, kind in (("shard", "fenced"), ("shard-unfenced", "unfenced")):
        spec = document["jobs"][job]
        assert (
            spec["strategy"]["matrix"] == f"${{{{ fromJSON(needs.plan.outputs.{kind}_matrix) }}}}"
        )
        assert spec["strategy"]["max-parallel"] == (
            f"${{{{ fromJSON(needs.plan.outputs.{kind}_max_parallel) }}}}"
        )
        assert spec["if"] == f"${{{{ needs.plan.outputs.has_{kind} == 'true' }}}}"
        assert spec["needs"] == "plan" and spec["name"] == "${{ matrix.label }}"
    for job in ("collect", "partition"):  # one leg per sharded key, both
        spec = document["jobs"][job]
        assert spec["strategy"]["matrix"] == "${{ fromJSON(needs.plan.outputs.collect_matrix) }}"


# ---- each fenced verdict artifact is bound to the job that produced it (bh-m0ze1f) -------------


@reads_workflow
def test_the_plan_splits_the_shards_by_the_validators_own_fence_list():
    plan = _workflow()["jobs"]["plan"]
    script = next(s["run"] for s in plan["steps"] if s.get("id") == "plan")
    assert '--not-applicable-keys "$FENCE_NOT_APPLICABLE_KEYS"' in script
    for name in ("fenced", "unfenced"):
        for output in (f"{name}_matrix", f"has_{name}", f"{name}_max_parallel"):
            assert plan["outputs"][output] == f"${{{{ steps.plan.outputs.{output} }}}}"
    assert "shard_matrix" not in plan["outputs"]


@reads_workflow
def test_only_the_binding_jobs_declare_outputs_one_binding_slot_each():
    """Job outputs are per job: an unfenced job (or the collect job) cannot write the fenced
    shard job's or the partition job's.  GitHub needs every output named, so each binding job
    declares exactly the writer's slots for its kind (bh-m0ze1f, bh-f0r49c)."""
    from beadhive.bootstrap.remote_attestation_writer import (
        BIND_SLOTS,
        COLLECT_BIND_SLOTS,
        bind_output,
    )

    jobs = _workflow()["jobs"]
    with_outputs = {name for name, job in jobs.items() if "outputs" in job}
    assert with_outputs == {"plan", "shard", "partition"}
    for job, kind, slots in (("shard", "verdict", BIND_SLOTS), ("partition", "collect", 32)):
        names = [bind_output(slot, kind) for slot in range(slots)]
        assert jobs[job]["outputs"] == {
            name: f"${{{{ steps.bind.outputs.{name} }}}}" for name in names
        }
    assert COLLECT_BIND_SLOTS == 32


@reads_workflow
def test_the_unfenced_shard_job_is_the_fenced_one_without_the_binding():
    jobs = _workflow()["jobs"]
    fenced, unfenced = jobs["shard"]["steps"], jobs["shard-unfenced"]["steps"]
    assert [step for step in fenced if step.get("id") != "bind"] == unfenced
    assert jobs["shard"]["timeout-minutes"] == jobs["shard-unfenced"]["timeout-minutes"]
    assert jobs["shard"]["runs-on"] == jobs["shard-unfenced"]["runs-on"]


@reads_workflow
def test_the_fenced_job_binds_the_id_its_own_verdict_upload_reported():
    steps = _workflow()["jobs"]["shard"]["steps"]
    ids = [step.get("id") for step in steps]
    bind = steps[ids.index("bind")]
    assert ids.index("upload1c") < ids.index("bind") < ids.index("upload2a")
    assert bind["if"] == "${{ !cancelled() && steps.request.outcome == 'success' }}"
    assert bind["env"] == {
        "SLOT": "${{ matrix.slot }}",
        "NAME": "${{ matrix.verdict_artifact }}",
        "ARTIFACT_ID": (
            "${{ steps.upload1a.outputs.artifact-id || steps.upload1b.outputs.artifact-id"
            " || steps.upload1c.outputs.artifact-id }}"
        ),
        "FIRST": "${{ steps.upload1a.outcome }}",
    }
    assert "remote_attestation_writer bind" in bind["run"]
    assert '--github-output "$GITHUB_OUTPUT"' in bind["run"]
    for upload in ("upload1a", "upload1b", "upload1c"):
        step = steps[ids.index(upload)]
        assert step["with"]["name"] == "${{ matrix.verdict_artifact }}"


@reads_workflow
def test_the_attest_job_counts_fenced_verdicts_only_by_the_ids_their_jobs_bound():
    steps = _workflow()["jobs"]["attest"]["steps"]
    ids = [step.get("id") for step in steps]
    bound = steps[ids.index("bound")]
    assert bound["env"] == {
        "FENCED_MATRIX": "${{ needs.plan.outputs.fenced_matrix }}",
        "BOUND": "${{ toJSON(needs.shard.outputs) }}",
        "COLLECT_MATRIX": "${{ needs.plan.outputs.collect_matrix }}",
        "COLLECTED": "${{ toJSON(needs.partition.outputs) }}",
    }
    assert "remote_attestation_writer bound-ids" in bound["run"]
    assert '--collect-matrix "$COLLECT_MATRIX" --collect-outputs "$COLLECTED"' in bound["run"]
    (by_id,) = [step for step in steps if "artifact-ids" in step.get("with", {})]
    # An empty artifact-ids would make the action download EVERY artifact of the run.
    assert by_id["if"] == "${{ steps.bound.outputs.ids != '' }}"
    assert by_id["continue-on-error"] is True
    assert by_id["with"] == {
        "artifact-ids": "${{ steps.bound.outputs.ids }}",
        "path": "${{ runner.temp }}/bh-validate/bound",
    }
    assert ids.index("bound") < steps.index(by_id)
    write = next(s for s in steps if "remote_attestation_writer attestation" in s.get("run", ""))
    assert steps.index(by_id) < steps.index(write)
    assert '--bound "$work/bound"' in write["run"]
    by_name = [s for s in steps if "pattern" in s.get("with", {})]
    assert all(s["with"]["path"].endswith("/bh-validate/artifacts") for s in by_name)
    # The collect documents come only by the ids the partition jobs bound (bh-f0r49c).
    assert [s["with"]["pattern"] for s in by_name] == ["verdict-*", "junit-*"]


@reads_workflow
def test_the_partition_job_binds_the_id_its_own_collect_upload_reported():
    """bh-f0r49c: as the fenced shard binds its verdict, each partition leg publishes its
    collect document's id in its own slot, after the last upload attempt."""
    steps = _workflow()["jobs"]["partition"]["steps"]
    ids = [step.get("id") for step in steps]
    bind = steps[ids.index("bind")]
    assert ids.index("upload3c") < ids.index("bind")
    assert bind["if"] == "${{ !cancelled() && steps.request.outcome == 'success' }}"
    assert bind["env"] == {
        "SLOT": "${{ matrix.slot }}",
        "NAME": "${{ matrix.collect_artifact }}",
        "ARTIFACT_ID": (
            "${{ steps.upload3a.outputs.artifact-id || steps.upload3b.outputs.artifact-id"
            " || steps.upload3c.outputs.artifact-id }}"
        ),
        "FIRST": "${{ steps.upload3a.outcome }}",
    }
    assert "remote_attestation_writer bind" in bind["run"]
    for upload in ("upload3a", "upload3b", "upload3c"):
        step = steps[ids.index(upload)]
        assert step["with"]["name"] == "${{ matrix.collect_artifact }}"
    # The first attempt never overwrites, so a squat shows as a 409 and the retry is warned of.
    assert "overwrite" not in steps[ids.index("upload3a")]["with"]


def test_the_workflow_path_is_a_validator_workflow():
    assert is_workflow_path(WORKFLOW_PATH)
    assert WORKFLOW_PATH in validator_paths(WORKFLOW_PATH)


@pytest.mark.reads_repo(paths=[".github/actions/validate-setup/action.yml"])
def test_the_setup_action_defaults_keep_the_single_checkout_lane_unchanged():
    action = yaml.safe_load(ACTION.read_text(encoding="utf-8"))
    assert action["inputs"]["tooling"]["default"] == "."
    assert action["inputs"]["candidate"]["default"] == "."
    assert action["inputs"]["profile"]["default"] == "full"  # validate.yml passes no profile
    steps = {step.get("name"): step for step in action["runs"]["steps"]}
    installer = steps["install the pinned toolchain (scripts/toolchain.toml)"]
    assert installer["env"]["TOOLING"] == "${{ inputs.tooling }}"
    assert '"$TOOLING/scripts/install_toolchain.py"' in installer["run"]
    for name in (
        "uv sync (venv, and an offline cache for the --offline package legs)",
        "rust toolchains (the rust key only)",
    ):
        assert steps[name]["working-directory"] == "${{ inputs.candidate }}"


# ---- the validator writes the fence proof (bh-08gx1e) -----------------------------------------


def _job_step(document: dict, job: str, predicate) -> dict:
    return next(step for step in document["jobs"][job]["steps"] if predicate(step))


@reads_workflow
def test_the_validators_fence_writes_the_proof_out_of_the_candidates_reach_for_the_verdict():
    document = _workflow()
    run = _job_step(document, "shard", lambda s: s.get("id") == "run")["run"]
    verdict = _job_step(
        document, "shard", lambda s: str(s.get("name", "")).startswith("write the verdicts")
    )["run"]
    proof = "$RUNNER_TEMP/bh-validate/fence/fence-proof.json"
    assert "python3 -I " in run  # no PYTHON* variable, user site or cwd runs as the validator
    assert f'--proof "{proof}"' in run
    assert '--fence-proof "$work/fence/fence-proof.json"' in verdict
    # Not in the candidate's checkout, nor in the report drop zone the fence binds writable.
    assert "candidate" not in proof and "reports" not in proof
    for text in (run, verdict):
        assert '--not-applicable-keys "$FENCE_NOT_APPLICABLE_KEYS"' in text
    attest = _job_step(
        document, "attest", lambda s: str(s.get("name", "")).startswith("write the key")
    )["run"]
    assert '--not-applicable-keys "$FENCE_NOT_APPLICABLE_KEYS"' in attest


@pytest.mark.reads_repo(paths=[".github/actions/validate-setup/action.yml"])
def test_the_candidates_uv_sync_runs_in_the_validators_containment_after_the_fence_is_up():
    """The sync builds the candidate's packages (their build hooks are candidate code): never on
    the bare runner, where it could rewrite the validator or the proof (bh-08gx1e)."""
    action = yaml.safe_load(ACTION.read_text(encoding="utf-8"))
    names = [str(step.get("name", "")) for step in action["runs"]["steps"]]
    fence = next(i for i, n in enumerate(names) if n.startswith("enable the fence"))
    sync = names.index("uv sync (venv, and an offline cache for the --offline package legs)")
    assert fence < sync
    run = action["runs"]["steps"][sync]["run"]
    assert (
        'contain=(python3 -I "$GITHUB_WORKSPACE/$TOOLING/scripts/validate_runner.py" fence'
        ' --share-network --checkout "$PWD" --)'
    ) in " ".join(run.split())
    commands = [line.strip() for line in run.splitlines() if "uv sync" in line]
    assert commands and all(
        line.startswith('"${contain[@]}"') or line.startswith("'UV_PROJECT_ENVIRONMENT")
        for line in commands
        if not line.startswith("#")
    ), commands


@reads_workflow
def test_the_junit_staging_copies_regular_files_only(tmp_path):
    """The report drop zone is writable inside the fence: a symlink the candidate plants there
    (to a runner file) is never followed into the uploaded artifact (bh-08gx1e)."""
    step = _job_step(
        _workflow(), "shard", lambda s: str(s.get("name", "")).startswith("stage the JUnit")
    )
    work = tmp_path / "runner" / "bh-validate"
    (work / "reports").mkdir(parents=True)
    (work / "run").mkdir()
    secret = tmp_path / "runner-file"
    secret.write_text("planted-dummy-not-a-secret\n", encoding="utf-8")
    (work / "reports" / "pytest-real.xml").write_text("<testsuites/>\n", encoding="utf-8")
    (work / "reports" / "pytest-planted.xml").symlink_to(secret)
    (work / "run" / "key.log").symlink_to(secret)
    (work / "run" / "junit-keys.txt.gz").write_bytes(b"keys")

    done = subprocess.run(
        ["bash", "-e", "-c", step["run"]],
        env={"PATH": os.environ["PATH"], "RUNNER_TEMP": str(tmp_path / "runner")},
        capture_output=True,
        text=True,
        check=False,
    )

    assert done.returncode == 0, done.stderr
    staged = sorted(path.name for path in (work / "junit").iterdir())
    assert staged == ["junit-keys.txt.gz", "pytest-real.xml"]


RETRY_WORKFLOWS = (WORKFLOW_PATH, ".github/workflows/validate.yml")


def _upload_groups(path: str):
    """Each upload site as its (attempt 1, 2, 3, infra) steps, in job order."""
    document = yaml.safe_load((ROOT / path).read_text(encoding="utf-8"))
    for job in document["jobs"].values():
        steps = job["steps"]
        for pos, step in enumerate(steps):
            if str(step.get("id", "")).startswith("upload") and step["id"].endswith("a"):
                yield job, steps[pos : pos + 6]


@pytest.mark.reads_repo(paths=list(RETRY_WORKFLOWS))
@pytest.mark.parametrize("path", RETRY_WORKFLOWS)
def test_every_artifact_upload_is_retried_boundedly_and_never_reruns_the_tests(path):
    """bh-rlgnua.4: a transient upload error re-runs the upload step only, at most 3 attempts."""
    document = yaml.safe_load((ROOT / path).read_text(encoding="utf-8"))
    uploads = [
        step
        for job in document["jobs"].values()
        for step in job["steps"]
        if str(step.get("uses", "")).startswith("actions/upload-artifact@")
    ]
    groups = list(_upload_groups(path))
    assert uploads and len(uploads) == 3 * len(groups)  # exactly three attempts per site
    for _job, (first, wait2, second, wait3, third, infra) in groups:
        sid = first["id"][:-1]
        assert first["continue-on-error"] and second["continue-on-error"]
        assert third["continue-on-error"]
        assert f"steps.{sid}a.outcome == 'failure'" in second["if"]
        assert f"steps.{sid}b.outcome == 'failure'" in third["if"]
        assert f"steps.{sid}c.outcome == 'failure'" in infra["if"]
        assert second["with"]["overwrite"] and third["with"]["overwrite"]
        for retry in (second, third):  # the same artifact, same files
            assert {k: v for k, v in retry["with"].items() if k != "overwrite"} == first["with"]
        assert "sleep" in wait2["run"] and "sleep" in wait3["run"]
        # Infra is reported, never a red job and never a pass: the step cannot fail the job.
        assert "::warning" in infra["run"] and "unknown" in infra["run"]
        assert "exit 1" not in infra["run"]
    # The tests are never re-run by the retry: the key run is a single step of each shard job.
    for name, job in document["jobs"].items():
        runs = [step for step in job["steps"] if step.get("id") == "run"]
        assert len(runs) == (1 if name in ("shard", "shard-unfenced", "leg") else 0), name


# ---- the collect job runs beside the shards; the partition check is data only (bh-kw7p2o) -----


def _ancestors(jobs: dict, name: str) -> set[str]:
    needs = jobs[name].get("needs") or []
    direct = {needs} if isinstance(needs, str) else set(needs)
    return direct.union(*(_ancestors(jobs, need) for need in direct))


def _critical_path(jobs: dict, minutes: dict[str, float]) -> tuple[float, list[str]]:
    """The longest chain of ``needs`` ending at ``attest``, with each job's wall time."""

    def longest(name: str) -> tuple[float, list[str]]:
        needs = jobs[name].get("needs") or []
        direct = [needs] if isinstance(needs, str) else list(needs)
        best = max((longest(need) for need in direct), default=(0.0, []))
        return best[0] + minutes[name], [*best[1], name]

    return longest("attest")


@reads_workflow
def test_the_collect_job_needs_only_the_plan_and_the_partition_waits_for_both():
    """Acceptance row 1: collect for a sharded key depends only on the plan, never on the shard
    jobs; the data-only partition job and the attest job wait for the shards AND the collect."""
    jobs = _workflow()["jobs"]
    assert jobs["collect"]["needs"] == "plan"
    assert _ancestors(jobs, "collect") == {"plan"}
    assert "shard" not in jobs["collect"]["if"]
    collect_text = yaml.safe_dump(jobs["collect"])
    assert "needs.shard" not in collect_text and "download-artifact" not in collect_text
    assert jobs["partition"]["needs"] == ["plan", "shard", "shard-unfenced", "collect"]
    # It runs whatever the shards' or the collection's result: a failure is a document too.
    assert jobs["partition"]["if"].startswith("${{ !cancelled() && needs.plan.result == 'success'")
    for job in ("partition", "attest"):
        assert {"shard", "shard-unfenced", "collect"} <= _ancestors(jobs, job), job
    assert "partition" in _ancestors(jobs, "attest")


@reads_workflow
def test_the_collect_job_is_off_the_critical_path_of_run_49759545432():
    """The job wall times of run 49759545432 (bh-tlbuoo's accepted finish-exact; minutes, from
    ``gh run view --json jobs``): plan 0.2, the slowest stateful shard 7.9, the slowest
    unfenced shard 4.7, ``collect stateful-of-4`` 3.6, attest 0.3.  The partition job is
    estimated at 0.3 (a checkout of the validator, two small downloads, one upload).  Before,
    the critical path was plan, shard, collect, attest (12.0 min); now the collect job runs
    beside the shards, so it is plan, shard, partition, attest (8.7 min)."""
    jobs = _workflow()["jobs"]
    minutes = {
        "plan": 0.2,
        "shard": 7.9,
        "shard-unfenced": 4.7,
        "collect": 3.6,
        "partition": 0.3,
        "attest": 0.3,
        "leg": 0.0,  # that run predates the leg-split keys (bh-b0sb1d)
        "legs-verdict": 0.0,
    }
    total, path = _critical_path(jobs, minutes)
    assert path == ["plan", "shard", "partition", "attest"]
    assert round(total, 1) == 8.7
    before = {name: dict(spec) for name, spec in jobs.items() if name != "partition"}
    before["collect"]["needs"] = ["plan", "shard", "shard-unfenced"]
    before["attest"]["needs"] = ["plan", "shard", "shard-unfenced", "collect"]
    old_total, old_path = _critical_path(before, minutes)
    assert old_path == ["plan", "shard", "collect", "attest"] and round(old_total, 1) == 12.0
    # Collect stays off the path unless it alone outlasts the slowest shard.
    assert _critical_path(jobs, minutes | {"collect": 7.8})[1][1] == "shard"


@reads_workflow
def test_the_partition_job_never_checks_out_or_runs_candidate_code():
    """Acceptance row 3 (trust ADR section 7): the job that compares the collected selection with
    the shards' test lists checks out the validator only, sets nothing up, runs nothing from a
    checkout of the candidate, and runs only the validator's partition check and collect
    document writer over downloaded data."""
    partition = _workflow()["jobs"]["partition"]
    assert "permissions" not in partition  # the workflow's contents: read; never id-token
    uses = [str(step.get("uses", "")) for step in partition["steps"] if step.get("uses")]
    assert {use.split("@")[0] for use in uses} == {
        "actions/checkout",
        "actions/download-artifact",
        "actions/upload-artifact",
    }
    (checkout,) = [s for s in partition["steps"] if "actions/checkout@" in str(s.get("uses"))]
    assert checkout["with"] == {
        "ref": TOOLING,
        "path": "tooling",
        "persist-credentials": False,
    }
    downloads = [
        s["with"] for s in partition["steps"] if "download-artifact@" in str(s.get("uses"))
    ]
    assert [d["pattern"] for d in downloads] == [
        "junit-${{ matrix.key }}-*-of-${{ matrix.count }}",
        "selection-${{ matrix.key }}-of-${{ matrix.count }}",
    ]
    assert all("artifact-ids" not in d and "candidate" not in d["path"] for d in downloads)
    commands: list[str] = []
    for step in partition["steps"]:
        assert "working-directory" not in step
        script = step.get("run", "").replace("\\\n", " ")
        assert "candidate" not in script and "validate-setup" not in script
        for word in ("uv ", "just ", "pytest", "git ", "bash ", "sh -c", "source ", "eval "):
            assert word not in script, (step.get("name"), word)
        commands += [" ".join(line.split()) for line in script.splitlines() if "python3" in line]
    assert commands == [
        "python3 -I tooling/scripts/validate_runner.py partition --key"
        ' "$KEY" --count "$COUNT" --shards-dir "$work/shards" --selection'
        ' "$work/selection/selection-$KEY-of-$COUNT" --tree "$TREE" --sha "$COMMIT"'
        ' --github-output "$GITHUB_OUTPUT"',
        'PYTHONPATH="$GITHUB_WORKSPACE/tooling/src" python3 -P'
        ' -m beadhive.bootstrap.remote_validation "${args[@]}"',
        'PYTHONPATH="$GITHUB_WORKSPACE/tooling/src" python3 -P'
        ' -m beadhive.bootstrap.remote_attestation_writer bind --slot "$SLOT" --name "$NAME"'
        ' --artifact-id "$ARTIFACT_ID" --first-attempt "$FIRST" --github-output "$GITHUB_OUTPUT"',
    ]


@reads_workflow
def test_the_collect_job_uploads_its_selection_as_data_and_writes_no_document():
    """The collect job runs candidate code, so it writes no document the run relies on: it
    uploads the selection, measured before any candidate code ran, and fails when the
    collection did."""
    steps = _workflow()["jobs"]["collect"]["steps"]
    assert not [s for s in steps if "bootstrap.remote_validation" in s.get("run", "")]
    ids = [step.get("id") for step in steps]
    request, collect = steps[ids.index("request")], steps[ids.index("collect")]
    setup = next(i for i, s in enumerate(steps) if "validate-setup" in str(s.get("uses", "")))
    assert ids.index("request") < setup < ids.index("collect")  # measured before the setup
    assert 'echo "tree=$tree" >>"$GITHUB_OUTPUT"' in request["run"]
    assert collect["env"]["TREE"] == "${{ steps.request.outputs.tree }}"
    assert collect["env"]["SHA"] == "${{ steps.request.outputs.sha }}"
    assert (
        'python3 -I "$GITHUB_WORKSPACE/tooling/scripts/validate_runner.py" collect'
        in (collect["run"])
    )
    names = {s["with"]["name"] for s in steps if "upload-artifact@" in str(s.get("uses", ""))}
    assert names == {"selection-${{ matrix.key }}-of-${{ matrix.count }}"}
    assert "COLLECT_OK" in steps[-1]["env"] and "exit 1" in steps[-1]["run"]


def _action_step(action: dict, prefix: str) -> dict:
    return next(s for s in action["runs"]["steps"] if str(s.get("name", "")).startswith(prefix))


@pytest.mark.reads_repo(paths=[".github/actions/validate-setup/action.yml"])
def test_the_collect_profile_skips_node_git_from_source_and_bubblewrap():
    """Acceptance row 4: the collect profile installs uv, just and bd only -- no Node, no git
    from source, no bubblewrap, no fence and no warm cache -- and pins the candidate's own
    isolation to none so no image's bwrap can fail the collection.  The full profile (every
    shard, and validate.yml) is unchanged."""
    action = yaml.safe_load(ACTION.read_text(encoding="utf-8"))
    skipped = "${{ inputs.profile != 'collect' }}"
    (node,) = [s for s in action["runs"]["steps"] if "setup-node" in str(s.get("uses", ""))]
    assert node["if"] == skipped
    assert _action_step(action, "enable the fence")["if"] == skipped
    assert _action_step(action, "git, the pinned version")["if"] == skipped  # bh-atzrge
    assert _action_step(action, "uv sync (venv, and an offline")["if"] == skipped
    assert "inputs.profile != 'collect'" in _action_step(action, "rust toolchains")["if"]
    slim = _action_step(action, "the collect profile's venv")
    assert slim["if"] == "${{ inputs.profile == 'collect' }}"
    assert "BH_ISOLATION=none" in slim["run"] and "warm-venv" not in slim["run"]
    assert "apt-get" not in slim["run"] and "bwrap" not in slim["run"]
    # The only uncontained sync is the collect profile's; every full-profile sync is contained.
    for step in action["runs"]["steps"]:
        run = step.get("run", "")
        if "uv sync" in run and '"${contain[@]}"' not in run:
            assert step is slim, step.get("name")


@pytest.mark.reads_repo(paths=[".github/actions/validate-setup/action.yml"])
@pytest.mark.parametrize(
    ("profile", "key", "calls"),
    [
        ("collect", "stateful", [["--tool", "uv", "--tool", "just", "--tool", "bd"]]),
        ("full", "stateful", [[]]),  # git is the next step's (bh-atzrge)
        ("full", "rust", [[], ["--tool", "cargo-deny"]]),
    ],
)
def test_the_installer_step_installs_only_what_the_profile_needs(tmp_path, profile, key, calls):
    """The installer step, run as written against a recording stand-in for the installer."""
    step = _action_step(
        yaml.safe_load(ACTION.read_text(encoding="utf-8")), "install the pinned toolchain"
    )
    tooling = tmp_path / "tooling"
    (tooling / "scripts").mkdir(parents=True)
    log = tmp_path / "calls.jsonl"
    (tooling / "scripts" / "install_toolchain.py").write_text(
        f"import json, sys\nopen({str(log)!r}, 'a').write(json.dumps(sys.argv[1:]) + '\\n')\n",
        encoding="utf-8",
    )
    env = {
        "PATH": os.environ["PATH"],
        "ATTEST_KEY": key,
        "TOOLING": str(tooling),
        "PROFILE": profile,
    }
    assert set(step["env"]) == set(env) - {"PATH"}
    done = subprocess.run(
        ["bash", "-e", "-c", step["run"]], env=env, capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stderr
    recorded = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    prefix = ["--prefix", "/opt/bh-validate/bin"]
    assert recorded == [prefix + extra for extra in calls]


@pytest.mark.reads_repo(paths=[".github/actions/validate-setup/action.yml"])
@pytest.mark.parametrize(("profile", "ok"), [("full", True), ("collect", True), ("slim", False)])
def test_an_unknown_setup_profile_is_refused(profile, ok):
    step = _action_step(yaml.safe_load(ACTION.read_text(encoding="utf-8")), "check the profile")
    done = subprocess.run(
        ["bash", "-e", "-c", step["run"]],
        env={"PATH": os.environ["PATH"], "PROFILE": profile},
        capture_output=True,
        text=True,
        check=False,
    )
    assert (done.returncode == 0) is ok, done.stdout


# ---- a leg-split key's legs run in parallel and fold into its one verdict (bh-b0sb1d) ----------


def _env(name: str) -> str:
    return _workflow()["env"][name]


@reads_workflow
def test_the_leg_keys_are_unsharded_keys_the_validator_runs_unfenced():
    from beadhive.bootstrap.remote_attestation_writer import parse_leg_keys
    from beadhive.modules.work.domain.remote_attestation import parse_fence_not_applicable_keys

    legs = parse_leg_keys(_env("LEG_KEYS"))
    assert legs == {"rust": 5}
    assert set(legs) <= parse_fence_not_applicable_keys(_env("FENCE_NOT_APPLICABLE_KEYS"))
    plan = _workflow()["jobs"]["plan"]
    script = next(s["run"] for s in plan["steps"] if s.get("id") == "plan")
    assert '--leg-keys "$LEG_KEYS"' in script
    for output in ("leg_matrix", "has_legs", "leg_max_parallel", "legs_matrix"):
        assert plan["outputs"][output] == f"${{{{ steps.plan.outputs.{output} }}}}"


@pytest.mark.reads_repo(paths=[WORKFLOW_PATH, "justfile"])
@pytest.mark.skipif(not __import__("shutil").which("just"), reason="just is not installed")
def test_each_rust_leaf_gets_a_leg_of_its_own(tmp_path, monkeypatch):
    from scripts import validate_runner as runner

    from beadhive.bootstrap.remote_attestation_writer import parse_leg_keys

    # A dry run only parses the justfile: run just on a copy outside the checkout, since a just
    # started in the checkout counts as a whole-tree read.
    (tmp_path / "justfile").write_text(
        (ROOT / "justfile").read_text(encoding="utf-8"), encoding="utf-8"
    )
    monkeypatch.chdir(tmp_path)
    leaves = runner.recipe_leaves(runner.just_dry_run("attest-rust", dict(os.environ)))
    legs = parse_leg_keys(_env("LEG_KEYS"))["rust"]
    assert len(leaves) == legs
    assert all(len(runner.assign_leaves(leaves, leg, legs)) == 1 for leg in range(1, legs + 1))


@reads_workflow
def test_the_legs_run_off_the_plan_and_the_attest_job_waits_for_their_one_verdict():
    jobs = _workflow()["jobs"]
    leg, combine = jobs["leg"], jobs["legs-verdict"]
    assert leg["needs"] == "plan" and _ancestors(jobs, "leg") == {"plan"}
    assert leg["if"] == "${{ needs.plan.outputs.has_legs == 'true' }}"
    assert leg["strategy"] == {
        "fail-fast": False,
        "max-parallel": "${{ fromJSON(needs.plan.outputs.leg_max_parallel) }}",
        "matrix": "${{ fromJSON(needs.plan.outputs.leg_matrix) }}",
    }
    assert leg["name"] == "${{ matrix.label }}" and "outputs" not in leg
    assert combine["needs"] == ["plan", "leg"]
    assert combine["if"] == (
        "${{ !cancelled() && needs.plan.result == 'success'"
        " && needs.plan.outputs.has_legs == 'true' }}"
    )
    assert combine["strategy"]["matrix"] == "${{ fromJSON(needs.plan.outputs.legs_matrix) }}"
    assert "legs-verdict" in jobs["attest"]["needs"]
    # The legs never wait for a shard job, and no shard job waits for a leg.
    for name in ("shard", "shard-unfenced", "collect", "partition"):
        assert "leg" not in _ancestors(jobs, name) and "legs-verdict" not in _ancestors(jobs, name)
    total, path = _critical_path(
        jobs,
        {name: 0.1 for name in jobs} | {"leg": 9.0},
    )
    assert path == ["plan", "leg", "legs-verdict", "attest"]


@reads_workflow
def test_the_leg_job_runs_the_validators_leg_runner_from_the_candidates_tree():
    steps = _workflow()["jobs"]["leg"]["steps"]
    (run,) = [step for step in steps if step.get("id") == "run"]
    assert run["working-directory"] == "candidate"
    script = " ".join(run["run"].replace("\\\n", " ").split())
    assert script == (
        'python3 -I "$GITHUB_WORKSPACE/tooling/scripts/validate_runner.py" leg --key "$KEY"'
        ' --leg "$LEG" --legs "$LEGS" --tree "$TREE" --sha "$SHA" --cache-mode "$CACHE_MODE"'
        ' ${CACHE_ENTRY:+--cache-entry "$CACHE_ENTRY"}'
        ' --out "$RUNNER_TEMP/bh-validate/leg" --not-applicable-keys "$FENCE_NOT_APPLICABLE_KEYS"'
        ' --github-output "$GITHUB_OUTPUT"'
    )
    # The tree and commit are measured before any candidate code runs, in a step of their own.
    ids = [step.get("id") for step in steps]
    assert ids.index("request") < ids.index("run")
    request = steps[ids.index("request")]
    assert 'echo "tree=$tree" >>"$GITHUB_OUTPUT"' in request["run"]
    uploads = [s for s in steps if str(s.get("uses", "")).startswith("actions/upload-artifact@")]
    assert {s["with"]["name"] for s in uploads} == {"${{ matrix.leg_artifact }}"}
    assert "verdict" not in yaml.safe_dump(uploads)  # a leg writes no verdict
    fail = steps[-1]
    assert fail["if"] == "${{ !cancelled() }}" and "exit 1" in fail["run"]


@reads_workflow
def test_the_legs_verdict_job_never_checks_out_or_runs_candidate_code():
    """The job that folds the legs into the key's one verdict checks out the validator only,
    fetches C as objects (its tree measured first-hand), sets nothing up and runs only the
    validator's combine and verdict writer over downloaded data."""
    combine = _workflow()["jobs"]["legs-verdict"]
    assert "permissions" not in combine
    uses = {str(step["uses"]).split("@")[0] for step in combine["steps"] if step.get("uses")}
    assert uses == {"actions/checkout", "actions/download-artifact", "actions/upload-artifact"}
    (checkout,) = [s for s in combine["steps"] if "actions/checkout@" in str(s.get("uses"))]
    assert checkout["with"] == {"ref": TOOLING, "path": "tooling", "persist-credentials": False}
    downloads = [s["with"] for s in combine["steps"] if "download-artifact@" in str(s.get("uses"))]
    assert downloads == [
        {
            "pattern": "leg-${{ matrix.key }}-leg-*-of-${{ matrix.legs }}",
            "path": "${{ runner.temp }}/bh-validate/legs",
        }
    ]
    commands: list[str] = []
    for step in combine["steps"]:
        assert "working-directory" not in step
        script = step.get("run", "").replace("\\\n", " ")
        assert "candidate" not in script and "validate-setup" not in script
        for word in ("uv ", "just ", "pytest", "bash ", "sh -c", "source ", "eval ", "checkout"):
            assert word not in script, (step.get("name"), word)
        commands += [" ".join(line.split()) for line in script.splitlines() if "python3" in line]
    assert commands == [
        'python3 -I tooling/scripts/validate_runner.py legs-combine --key "$KEY" --legs "$LEGS"'
        ' --legs-dir "$work/legs" --tree "$TREE" --sha "$COMMIT" --out "$work/run"'
        ' --proof "$work/fence/fence-proof.json" --not-applicable-keys'
        ' "$FENCE_NOT_APPLICABLE_KEYS" --github-output "$GITHUB_OUTPUT"',
        'PYTHONPATH="$GITHUB_WORKSPACE/tooling/src" python3 -P'
        ' -m beadhive.bootstrap.remote_validation "${args[@]}"',
    ]
    uploads = [s for s in combine["steps"] if "upload-artifact@" in str(s.get("uses"))]
    assert {s["with"]["name"] for s in uploads} == {
        "${{ matrix.verdict_artifact }}",
        "${{ matrix.junit_artifact }}",
    }


@reads_workflow
def test_the_legs_verdict_is_the_keys_one_verdict_measured_first_hand():
    steps = _workflow()["jobs"]["legs-verdict"]["steps"]
    (write,) = [s for s in steps if "remote_validation" in s.get("run", "")]
    script = write["run"]
    assert '--tree "$(git -C tooling rev-parse "$COMMIT^{tree}")"' in script
    assert '--sha "$(git -C tooling rev-parse "$COMMIT^{commit}")"' in script
    assert '--index "$INDEX" --count "$COUNT"' in script and "--no-junit" in script
    assert '--cache-mode "${CACHE_MODE:-none}"' in script
    assert "args+=(--error" in script  # a missing or inconsistent leg: error, never a pass
    assert write["env"]["RC"] == "${{ steps.combine.outputs.rc }}"
    fail = steps[-1]
    assert fail["env"]["OK"] == "${{ steps.combine.outputs.legs_ok }}" and "exit 1" in fail["run"]


@reads_workflow
def test_the_legs_compile_cache_is_opt_in_exact_and_advisory(tmp_path):
    """Acceptance row 3: the cache is keyed on the lockfile and the toolchain (the validator's
    cache-key), restored by that exact key with no prefix fallback, off unless the operator
    turns it on, and whatever a leg did with it is recorded so the verifier counts only a cold
    run (``none``).  A leg never saves (bh-jai6x3, LC.2): there is no save step, and a clean miss
    is a cold run."""
    assert _env("LEG_CACHE") == "${{ vars.BH_VALIDATE_LEG_CACHE == 'on' && 'on' || 'off' }}"
    steps = _workflow()["jobs"]["leg"]["steps"]
    by_id = {step.get("id"): step for step in steps if step.get("id")}
    key = by_id["cache-key"]
    assert key["if"] == "${{ inputs.seed_identity != '' || env.LEG_CACHE == 'on' }}"
    assert 'validate_runner.py" cache-key' in key["run"] and "--checkout candidate" in key["run"]
    caches = [s for s in steps if str(s.get("uses", "")).startswith("actions/cache")]
    assert [s["uses"].split("@")[0] for s in caches] == ["actions/cache/restore"]
    (restore,) = caches
    assert PINNED.fullmatch(restore["uses"].split(" ")[0])
    assert restore["continue-on-error"] is True  # a cache problem is never a red or green key
    assert restore["with"]["key"] == "${{ steps.cache-key.outputs.cache_key }}"
    assert set(restore["with"]) == {"key", "path"}  # no restore-keys: exact keys only
    assert "candidate/target" in restore["with"]["path"].split()
    assert restore["if"] == (
        "${{ steps.cache-key.outputs.enabled == 'true'"
        " && ((inputs.seed_identity != '' && steps.seed.outputs.restore == 'true')"
        " || (inputs.seed_identity == '' && env.LEG_CACHE == 'on')) }}"
    )
    ids = [step.get("id") for step in steps]
    assert ids.index("seed") < ids.index("restore") < ids.index("cache-mode") < ids.index("run")
    assert by_id["run"]["env"]["CACHE_MODE"] == "${{ steps.cache-mode.outputs.mode }}"
    for name in ("legs-verdict", "attest", "plan", "partition"):
        assert "actions/cache" not in yaml.safe_dump(_workflow()["jobs"][name]), name

    def mode(enabled: str, outcome: str, hit: str) -> str:
        out = tmp_path / "out"
        out.write_text("")
        env = {"PATH": os.environ["PATH"], "GITHUB_OUTPUT": str(out), "ENABLED": enabled}
        env |= {"OUTCOME": outcome, "HIT": hit}
        subprocess.run(["bash", "-e", "-c", by_id["cache-mode"]["run"]], env=env, check=True)
        return out.read_text().strip()

    assert mode("false", "", "") == "mode=none"  # off (the default): a cold run, it counts
    assert mode("true", "success", "") == "mode=none"  # a miss: built cold, never saved
    assert mode("true", "success", "true") == "mode=restore-unverified"
    assert mode("true", "failure", "") == "mode=restore-unverified"  # partway: never none


@reads_workflow
def test_the_seeded_cache_is_verified_before_the_restore_and_settled_straight_after(tmp_path):
    """bh-envkyx (Amendment LC, LC.2): with a seed_identity the leg runs the validator's seed
    verifier from the tooling checkout BEFORE the restore (which runs only on its say-so) and
    settles the mode straight after it; the job's token is passed only to the verifier step and
    the validator's own setup action (its git download, amendment GP), every failure is a cold
    ``none`` and never red, and a crashed verifier still wipes the paths."""
    steps = _workflow()["jobs"]["leg"]["steps"]
    by_id = {step.get("id"): step for step in steps if step.get("id")}
    ids = [step.get("id") for step in steps]
    seed = by_id["seed"]
    assert seed["if"] == (
        "${{ inputs.seed_identity != '' && steps.cache-key.outputs.enabled == 'true' }}"
    )
    assert 'tooling/scripts/validate_leg_seed.py" prepare' in seed["run"]
    assert 'echo "restore=false" >>"$GITHUB_OUTPUT"' in seed["run"]  # a crash is a cold run
    assert seed["env"]["SEED_IDENTITY"] == "${{ inputs.seed_identity }}"
    assert seed["env"]["TRUSTED_ROOT_SHA256"] == "${{ inputs.seed_trusted_root_sha256 }}"
    assert "continue-on-error" not in seed  # it never fails: the shell catches the script
    holders = [step.get("id") or step.get("name") for step in steps if "github.token" in str(step)]
    assert holders == ["seed"]  # the token is passed to no step that runs candidate code
    setups = [step["uses"] for step in steps if "validate-setup" in str(step.get("uses", ""))]
    assert setups == ["./tooling/.github/actions/validate-setup"]  # the validator's, not C's
    assert ids.index("cache-key") < ids.index("seed") < ids.index("restore")
    assert ids.index("restore") + 1 == ids.index("cache-mode")  # nothing writes in between
    assert by_id["run"]["env"]["CACHE_ENTRY"] == "${{ steps.cache-mode.outputs.cache_entry }}"
    settle = by_id["cache-mode"]
    assert settle["env"]["SEEDED"] == (
        "${{ inputs.seed_identity != '' && steps.cache-key.outputs.enabled == 'true' }}"
    )
    assert 'tooling/scripts/validate_leg_seed.py" settle' in settle["run"]

    workspace = tmp_path / "ws"
    home = tmp_path / "home"
    for root in ("ws/candidate/target", "home/.cargo/registry/index", "home/.cargo/git/db"):
        (tmp_path / root).mkdir(parents=True)
        (tmp_path / root / "planted").write_text("left by a partial extraction")

    def settled(tooling: Path, **env: str) -> dict[str, str]:
        (workspace / "tooling").unlink(missing_ok=True)
        (workspace / "tooling").symlink_to(tooling)
        out = tmp_path / "out"
        out.write_text("")
        base = {"PATH": os.environ["PATH"], "HOME": str(home), "GITHUB_OUTPUT": str(out)}
        base |= {"GITHUB_WORKSPACE": str(workspace), "SEEDED": "true", "CACHE_KEY": "k"}
        subprocess.run(
            ["bash", "-e", "-c", settle["run"]], env=base | env, cwd=workspace, check=True
        )
        lines = [line.split("=", 1) for line in out.read_text().splitlines()]
        return dict(lines)

    # The real verifier: a hit nobody verified is wiped and runs cold.
    got = settled(ROOT, PLANNED="", OUTCOME="success", HIT="true")
    assert got["mode"] == "none" and got["cache_entry"] == ""
    assert not (workspace / "candidate/target").exists()
    assert not (home / ".cargo/registry/index").exists() and not (home / ".cargo/git/db").exists()
    # A verifier that cannot even run: the shell wipes the paths itself and records none.
    (workspace / "candidate/target").mkdir(parents=True)
    (workspace / "candidate/target/planted").write_text("x")
    broken = tmp_path / "broken"
    (broken / "scripts").mkdir(parents=True)
    (broken / "scripts/validate_leg_seed.py").write_text("raise SystemExit(3)\n")
    got = settled(broken, PLANNED="true", OUTCOME="success", HIT="true")
    assert got == {"mode": "none", "cache_entry": ""}
    assert not (workspace / "candidate/target").exists()
