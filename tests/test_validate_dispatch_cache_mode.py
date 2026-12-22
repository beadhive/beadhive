"""No job of a validation run can save a cache entry (bh-jai6x3; trust ADR Amendment LC, LC.2).

``validate-dispatch.yml`` declares ``cache-mode: read`` at workflow level (bh-64mw8a
Recommendation 2, E13): a ``workflow_dispatch`` run otherwise defaults to ``write``, and every job
that runs a candidate's code holds the job's runtime token.  These tests pin the declaration, that
no job overrides it, that the jobs which run candidate code are the ones this file knows about
(so a new one cannot slip in unexamined), and that no cache save step is left anywhere.

They also cover the probe that shows GitHub enforces the mode server-side
(``docs/runbooks/cache-mode-probe.md``): its workflow's shape, and its direct-save script against
a fake cache service, including that the job's token never reaches its output.  No network, no
GitHub; planted dummy credentials only.
"""

from __future__ import annotations

import functools
import importlib.util
import io
import json
import re
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW_PATH = ".github/workflows/validate-dispatch.yml"
ACTION_PATH = ".github/actions/validate-setup/action.yml"
PROBE_DIR = ".github/probes/cache-mode"
CANDIDATE = "${{ needs.plan.outputs.commit }}"
#: The jobs that run a candidate's code: the shards' key runs, the collection and the legs.
CANDIDATE_JOBS = {"shard", "shard-unfenced", "collect", "leg"}
READ_ONLY = {"read", "none"}
#: GitHub's cache-mode values (bh-64mw8a E13).
MODES = {"read", "write", "write-only", "none"}

reads_workflow = pytest.mark.reads_repo(paths=[WORKFLOW_PATH, ACTION_PATH])
reads_probe = pytest.mark.reads_repo(paths=[f"{PROBE_DIR}/**", WORKFLOW_PATH])

#: Planted dummies: never a real credential.
TOKEN = "planted-runtime-token-0123456789"
UPLOAD = "https://blob.example.invalid/c/entry?sig=planted-sas-secret"
RESULTS = "https://results.example.invalid/"


def _workflow(path: str = WORKFLOW_PATH) -> dict:
    return yaml.safe_load((ROOT / path).read_text(encoding="utf-8"))


def _effective(document: dict, job: str) -> str:
    """GitHub's rule: the job's mode, else the workflow's, else ``write`` (a trusted trigger)."""
    return document["jobs"][job].get("cache-mode") or document.get("cache-mode") or "write"


def _runs_candidate_code(job: dict) -> bool:
    for step in job["steps"]:
        uses = str(step.get("uses", ""))
        if (
            uses.startswith("actions/checkout@")
            and (step.get("with") or {}).get("ref") == CANDIDATE
        ):
            return True
        if uses == "./tooling/.github/actions/validate-setup":
            return True  # the candidate's `uv sync`: its build hooks are candidate code
    return False


@reads_workflow
def test_the_workflow_declares_cache_mode_read_and_no_job_overrides_it():
    document = _workflow()
    assert document["cache-mode"] == "read"
    overrides = {
        name: job["cache-mode"] for name, job in document["jobs"].items() if "cache-mode" in job
    }
    assert overrides == {}
    assert {_effective(document, name) for name in document["jobs"]} == {"read"}


@reads_workflow
def test_every_job_that_runs_candidate_code_is_known_and_read_only():
    document = _workflow()
    running = {name for name, job in document["jobs"].items() if _runs_candidate_code(job)}
    assert running == CANDIDATE_JOBS  # a new candidate job must be examined here first
    for name in running:
        assert _effective(document, name) in READ_ONLY, name


@reads_workflow
def test_no_step_of_the_workflow_or_the_setup_action_can_save_a_cache():
    """``actions/cache`` (restore + post-step save) and ``actions/cache/save`` are both saves;
    the legs' opt-in compile cache is restore-only."""
    document = _workflow()
    for name, job in document["jobs"].items():
        for step in job["steps"]:
            uses = str(step.get("uses", ""))
            assert not uses.startswith(("actions/cache@", "actions/cache/save@")), (name, uses)
    action = (ROOT / ACTION_PATH).read_text(encoding="utf-8")
    assert "actions/cache" not in action
    assert not re.search(r"enable-cache:\s*true", action)  # setup-uv's own save


# ---- the probe (docs/runbooks/cache-mode-probe.md) ------------------------------------------


@reads_probe
def test_the_probe_declares_the_mode_as_validate_dispatch_does_and_only_seed_writes():
    probe = _workflow(f"{PROBE_DIR}/probe-workflow.yml")
    assert probe["cache-mode"] == _workflow()["cache-mode"] == "read"
    assert {name: _effective(probe, name) for name in probe["jobs"]} == {
        "seed": "write",
        "probe": "read",
        "verify": "none",
    }
    for name in probe["jobs"]:
        assert _effective(probe, name) in MODES
    assert probe[True] == {"push": {"branches": ["bh/validate/cache-mode-probe-**"]}}
    assert probe["permissions"] == {"contents": "read"}
    assert probe["jobs"]["verify"]["permissions"] == {"contents": "read", "actions": "read"}


@reads_probe
def test_the_probe_uses_validate_dispatchs_own_cache_pins_and_the_direct_save_action():
    text = (ROOT / WORKFLOW_PATH).read_text(encoding="utf-8")
    (restore_pin,) = set(re.findall(r"actions/cache/restore@[0-9a-f]{40}", text))
    probe = _workflow(f"{PROBE_DIR}/probe-workflow.yml")
    steps = probe["jobs"]["probe"]["steps"]
    uses = [str(step.get("uses", "")) for step in steps]
    assert restore_pin in uses
    assert f"./{PROBE_DIR}" in uses
    restore = steps[uses.index(restore_pin)]
    assert set(restore["with"]) == {"key", "path"}  # the leg's shape: exact key, no prefix
    action = yaml.safe_load((ROOT / PROBE_DIR / "action.yml").read_text(encoding="utf-8"))
    assert action["runs"] == {"using": "node24", "main": "index.js"}
    assert set(action["inputs"]) == {"key", "summary"}


@reads_probe
def test_the_probe_never_puts_the_token_in_a_run_block_or_an_argument():
    probe = _workflow(f"{PROBE_DIR}/probe-workflow.yml")
    for job in probe["jobs"].values():
        for step in job["steps"]:
            run = step.get("run", "")
            assert "${{" not in run
            assert "ACTIONS_RUNTIME_TOKEN" not in run and "secrets." not in run
            assert "env" not in run.split() and "printenv" not in run
    index = (ROOT / PROBE_DIR / "index.js").read_text(encoding="utf-8")
    assert "ACTIONS_RUNTIME_TOKEN" not in index  # it stays in the child's environment only


@functools.cache
def _probe():
    """The probe script, loaded by path (it is a runbook artifact, not an importable module)."""
    path = ROOT / PROBE_DIR / "cache_write_probe.py"
    spec = importlib.util.spec_from_file_location("bh_cache_write_probe", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses resolve their module while it executes
    spec.loader.exec_module(module)
    return module


class FakeService:
    """The cache service as the probe sees it; ``mode`` decides like GitHub documents."""

    def __init__(self, probe, mode: str, *, denial: str | None = None, echo: bool = False):
        self.probe = probe
        self.mode = mode
        self.denial = denial or "cache write denied: the job's token is read-only"
        self.echo = echo  # a careless service that echoes the credential back
        self.calls: list[tuple[str, str, dict]] = []
        self.entries: list[str] = []

    def __call__(self, method, url, headers, body):
        self.calls.append((method, url, dict(headers)))
        reply = self.probe.Response
        if method == "PUT":
            assert url == UPLOAD
            return reply(201, b"")
        assert headers["Authorization"] == f"Bearer {TOKEN}"
        request = json.loads(body)
        if url.endswith("/CreateCacheEntry"):
            if self.mode not in ("write", "write-only"):
                msg = self.denial + (f" token={TOKEN}" if self.echo else "")
                return reply(403, json.dumps({"code": "permission_denied", "msg": msg}).encode())
            return reply(200, json.dumps({"ok": True, "signed_upload_url": UPLOAD}).encode())
        assert url.endswith("/FinalizeCacheEntryUpload"), url
        self.entries.append(request["key"])
        return reply(200, json.dumps({"ok": True, "entry_id": "42"}).encode())


def _save(service, environ=None, extra=()):
    probe = service.probe
    out = io.StringIO()
    env = (
        {"ACTIONS_RUNTIME_TOKEN": TOKEN, "ACTIONS_RESULTS_URL": RESULTS}
        if environ is None
        else environ
    )
    code = probe.main(["save", "--key", "k-1", *extra], environ=env, transport=service, out=out)
    return code, out.getvalue()


@reads_probe
def test_a_read_only_token_is_refused_at_create_with_the_documented_denial(tmp_path):
    probe = _probe()
    service = FakeService(probe, "read")
    summary = tmp_path / "direct-save.json"
    code, out = _save(service, extra=("--summary", str(summary)))
    assert code == 0
    assert [url.rsplit("/", 1)[-1] for _, url, _ in service.calls] == ["CreateCacheEntry"]
    assert service.calls[0][1] == RESULTS + probe.SERVICE + "CreateCacheEntry"
    recorded = json.loads(summary.read_text(encoding="utf-8"))
    assert recorded["stage"] == "create" and recorded["status"] == 403
    assert recorded["created"] is False and recorded["denied"] is True
    assert service.entries == []


@reads_probe
def test_a_save_that_gets_through_fails_the_probe_and_leaks_no_upload_url():
    probe = _probe()
    service = FakeService(probe, "write")
    code, out = _save(service)
    assert code == 1
    assert "save got through" in out
    assert [method for method, _, _ in service.calls] == ["POST", "PUT", "POST"]
    assert service.entries == ["k-1"]
    assert UPLOAD not in out and "planted-sas-secret" not in out


@reads_probe
def test_a_refusal_without_the_documented_denial_fails_the_probe():
    probe = _probe()
    code, out = _save(FakeService(probe, "none", denial="forbidden"))
    assert code == 1
    assert "not the documented denial" in out


@reads_probe
def test_the_token_never_reaches_the_output_even_when_the_service_echoes_it(tmp_path):
    probe = _probe()
    summary = tmp_path / "s.json"
    code, out = _save(FakeService(probe, "read", echo=True), extra=("--summary", str(summary)))
    assert code == 0
    assert TOKEN not in out and TOKEN not in summary.read_text(encoding="utf-8")
    assert "***" in out


@reads_probe
def test_without_the_credential_the_probe_names_the_variables_and_calls_nothing():
    probe = _probe()
    service = FakeService(probe, "read")
    code, out = _save(service, environ={})
    assert code == 2
    assert "ACTIONS_RUNTIME_TOKEN" in out and "ACTIONS_RESULTS_URL" in out
    assert service.calls == []


@reads_probe
@pytest.mark.parametrize(
    ("keys", "code"),
    [(["bh-seed"], 0), (["bh-seed", "bh-direct"], 1), ([], 1)],
)
def test_the_listing_check_wants_no_probe_entry_and_the_seed(tmp_path, keys, code):
    probe = _probe()
    listing = tmp_path / "caches.json"
    pages = [{"total_count": len(keys), "actions_caches": [{"key": key} for key in keys]}]
    listing.write_text(json.dumps(pages), encoding="utf-8")
    out = io.StringIO()
    argv = ["absent", "--listing", str(listing), "--key", "bh-direct", "--present", "bh-seed"]
    assert probe.main(argv, out=out) == code
