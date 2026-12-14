"""The phase-2 workflow's shape (bh-rvl3a7): dispatch on main, two checkouts, isolated signing.

No network and no GitHub: the workflow and the setup action are checked as data.  The real proof
of the two-checkout isolation is the push-trigger twin run recorded on the bead (GH1 runbook,
``docs/runbooks/gh1-validate-dispatch.md``); this pins the shape that proof ran.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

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
    assert set(inputs) == {"sha", "wrapper", "bead", "corr", "backend", "sign"}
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
        assert bool(candidate) == (name in ("shard", "collect")), name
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
    assert attest["needs"] == ["plan", "shard", "collect"]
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


@reads_workflow
def test_the_shard_verdict_carries_the_dispatched_backend_name():
    shard = _workflow()["jobs"]["shard"]
    write = next(s for s in shard["steps"] if "remote_validation" in s.get("run", ""))
    assert write["env"]["BACKEND"] == "${{ needs.plan.outputs.backend }}"
    assert '--producer-backend "$BACKEND"' in write["run"]
    assert "BH_PRODUCER_BACKEND" not in WORKFLOW.read_text(encoding="utf-8")


@reads_workflow
def test_the_shard_and_collect_matrices_are_the_contracts():
    document = _workflow()
    shard = document["jobs"]["shard"]["strategy"]
    assert shard["matrix"] == "${{ fromJSON(needs.plan.outputs.shard_matrix) }}"
    assert shard["max-parallel"] == "${{ fromJSON(needs.plan.outputs.max_parallel) }}"
    collect = document["jobs"]["collect"]["strategy"]
    assert collect["matrix"] == "${{ fromJSON(needs.plan.outputs.collect_matrix) }}"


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
