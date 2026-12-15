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
    assert set(inputs) == {"sha", "wrapper", "bead", "corr", "backend", "sign", "purpose"}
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
    assert with_permissions == {"attest": SIGNING}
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
        assert bool(candidate) == (name in ("shard", "shard-unfenced", "collect")), name
    # The setup action comes from the validator's checkout, never the candidate's.
    setups = [s for _, s in _steps(document) if "validate-setup" in str(s.get("uses", ""))]
    assert setups and all(
        s["uses"] == "./tooling/.github/actions/validate-setup"
        and s["with"]
        == {"key": "${{ matrix.key }}", "tooling": "tooling", "candidate": "candidate"}
        for s in setups
    )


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
    assert attest["needs"] == ["plan", "shard", "shard-unfenced", "collect"]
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
    assert "actions/cache" not in text  # phase 2 runs cold until a signed seed manifest exists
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
@pytest.mark.parametrize("job", ["shard", "collect"])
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
    """bh-gbbdbz acceptance row 1: the shard and collect steps of the workflow, run as written
    (the validator from ``tooling/src``, the candidate measured in ``candidate/``) for an entry
    named ``backend``, write documents that pass the client's identity check and reconcile for
    a run of that entry -- the checks the routed backend's fetch applies."""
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
        "COLLECT_OK": "true",
        "DISJOINT": "true",
        "SELECTED": "2",
        "DESELECTED": "0",
    }
    _run_step(_writer("collect"), collect_env, workspace)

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
    collect = document["jobs"]["collect"]
    assert collect["strategy"]["matrix"] == "${{ fromJSON(needs.plan.outputs.collect_matrix) }}"
    assert collect["needs"] == ["plan", "shard", "shard-unfenced"]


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
def test_only_the_fenced_shard_job_declares_outputs_one_binding_slot_each():
    """Job outputs are per job: an unfenced job cannot write the fenced job's.  GitHub needs
    every output named, so the fenced job declares exactly the writer's slots."""
    from beadhive.bootstrap.remote_attestation_writer import BIND_SLOTS, bind_output

    jobs = _workflow()["jobs"]
    with_outputs = {name for name, job in jobs.items() if "outputs" in job}
    assert with_outputs == {"plan", "shard"}
    names = [bind_output(slot) for slot in range(BIND_SLOTS)]
    assert jobs["shard"]["outputs"] == {
        name: f"${{{{ steps.bind.outputs.{name} }}}}" for name in names
    }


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
    }
    assert "remote_attestation_writer bound-ids" in bound["run"]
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


def test_the_workflow_path_is_a_validator_workflow():
    assert is_workflow_path(WORKFLOW_PATH)
    assert WORKFLOW_PATH in validator_paths(WORKFLOW_PATH)


@pytest.mark.reads_repo(paths=[".github/actions/validate-setup/action.yml"])
def test_the_setup_action_defaults_keep_the_single_checkout_lane_unchanged():
    action = yaml.safe_load(ACTION.read_text(encoding="utf-8"))
    assert action["inputs"]["tooling"]["default"] == "."
    assert action["inputs"]["candidate"]["default"] == "."
    steps = {step.get("name"): step for step in action["runs"]["steps"]}
    installer = steps["install the pinned toolchain (scripts/toolchain.toml)"]
    assert installer["env"]["TOOLING"] == "${{ inputs.tooling }}"
    assert '"$TOOLING/scripts/install_toolchain.py"' in installer["run"]
    for name in (
        "uv sync (venv, and an offline cache for the --offline package legs)",
        "rust toolchains (the rust key only)",
    ):
        assert steps[name]["working-directory"] == "${{ inputs.candidate }}"


@pytest.mark.reads_repo(paths=[".github/actions/validate-setup/action.yml"])
def test_the_setup_action_disables_the_microsoft_apt_source_before_apt_get_update():
    action = yaml.safe_load(ACTION.read_text(encoding="utf-8"))
    steps = action["runs"]["steps"]
    fence = next(s for s in steps if str(s.get("name", "")).startswith("enable the fence"))
    run = fence["run"]
    removal = run.index("rm -f /etc/apt/sources.list.d/microsoft-prod.list")
    assert removal < run.index("retry sudo apt-get update")
    assert "retry sudo apt-get update" in run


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
        assert len(runs) == (1 if name in ("shard", "shard-unfenced") else 0), name
