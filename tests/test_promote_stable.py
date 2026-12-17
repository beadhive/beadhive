"""The stable promotion: operator-only, soaked, fast-forward only (release-channels ADR D1).

The gate and soak checks judge recorded GitHub API shapes; the fast-forward runs against a
scratch repository (a bare "origin" under tmp_path), never a real remote.
"""

from __future__ import annotations

import copy
import importlib.util
import json
import re
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from ruamel.yaml import YAML

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "promote-stable.py"
WORKFLOW = ROOT / ".github" / "workflows" / "promote-stable.yml"
SPEC = importlib.util.spec_from_file_location("promote_stable", SCRIPT)
assert SPEC and SPEC.loader
PROMOTE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(PROMOTE)

OPERATOR = "operator-login"

# ---- the environment gate ------------------------------------------------------------------

#: The shape `GET /repos/{o}/{r}/environments/stable-channel` returns for the configured gate.
ENVIRONMENT = {
    "name": "stable-channel",
    "can_admins_bypass": False,
    "protection_rules": [
        {
            "type": "required_reviewers",
            "prevent_self_review": False,
            "reviewers": [{"type": "User", "reviewer": {"login": OPERATOR}}],
        },
        {"type": "branch_policy"},
    ],
    "deployment_branch_policy": {"protected_branches": False, "custom_branch_policies": True},
}
#: `GET .../environments/stable-channel/deployment-branch-policies`.
BRANCH_POLICIES = {"total_count": 1, "branch_policies": [{"name": "main", "type": "branch"}]}
#: `GET .../actions/runs/{run_id}/approvals`.
APPROVALS = [
    {
        "state": "approved",
        "comment": "soak evidence checked",
        "environments": [{"name": "stable-channel"}],
        "user": {"login": OPERATOR},
    }
]


def _gate(**overrides: object) -> list[str]:
    kwargs: dict[str, object] = {
        "environment": copy.deepcopy(ENVIRONMENT),
        "branch_policies": copy.deepcopy(BRANCH_POLICIES),
        "approvals": copy.deepcopy(APPROVALS),
        "operator": OPERATOR,
        "actor": OPERATOR,
        "ref": "refs/heads/main",
    }
    kwargs.update(overrides)
    return PROMOTE.check_gate(**kwargs)


def _environment(**changes: object) -> dict:
    environment = copy.deepcopy(ENVIRONMENT)
    environment.update(changes)
    return environment


def _reviewers(*reviewers: dict) -> dict:
    environment = copy.deepcopy(ENVIRONMENT)
    environment["protection_rules"][0]["reviewers"] = list(reviewers)
    return environment


def test_the_configured_gate_passes_and_is_audited() -> None:
    lines = _gate(actor="Operator-Login")  # GitHub logins are case-insensitive
    text = "\n".join(lines)
    assert "required reviewer `operator-login` only, admin bypass off" in text
    assert "approved by | `operator-login`: soak evidence checked" in text


@pytest.mark.parametrize(
    ("overrides", "refusal"),
    [
        # An auto-created environment: no variable, no protection rules.
        ({"operator": ""}, "STABLE_CHANNEL_OPERATOR is unset"),
        ({"operator": "   "}, "STABLE_CHANNEL_OPERATOR is unset"),
        ({"environment": _environment(protection_rules=[])}, "no required-reviewers rule"),
        ({"environment": None}, "could not read"),
        ({"environment": _environment(name="other")}, "could not read"),
        # Not the operator, or not the operator alone.
        ({"actor": "dev-agent"}, "only the operator dispatches"),
        ({"environment": _reviewers()}, "not the operator alone"),
        (
            {"environment": _reviewers({"type": "User", "reviewer": {"login": "someone"}})},
            "not the operator alone",
        ),
        (
            {
                "environment": _reviewers(
                    {"type": "User", "reviewer": {"login": OPERATOR}},
                    {"type": "User", "reviewer": {"login": "someone"}},
                )
            },
            "not the operator alone",
        ),
        (
            {"environment": _reviewers({"type": "Team", "reviewer": {"slug": "maintainers"}})},
            "not the operator alone",
        ),
        # Admin bypass on, or not stated.
        ({"environment": _environment(can_admins_bypass=True)}, "bypass"),
        ({"environment": _environment(can_admins_bypass=None)}, "bypass"),
        # Deployable from more than main.
        ({"ref": "refs/heads/feature"}, "runs from refs/heads/main only"),
        ({"ref": "refs/tags/v0.49.8"}, "runs from refs/heads/main only"),
        ({"environment": _environment(deployment_branch_policy=None)}, "not limited"),
        (
            {
                "environment": _environment(
                    deployment_branch_policy={
                        "protected_branches": True,
                        "custom_branch_policies": False,
                    }
                )
            },
            "not limited",
        ),
        ({"branch_policies": None}, "not exactly branch 'main'"),
        (
            {
                "branch_policies": {
                    "branch_policies": [
                        {"name": "main", "type": "branch"},
                        {"name": "v*", "type": "tag"},
                    ]
                }
            },
            "not exactly branch 'main'",
        ),
        (
            {"branch_policies": {"branch_policies": [{"name": "*", "type": "branch"}]}},
            "not exactly branch 'main'",
        ),
        # The run itself was not approved by the operator for this environment.
        ({"approvals": []}, "no approval"),
        ({"approvals": None}, "no approval"),
        ({"approvals": [{**APPROVALS[0], "state": "rejected"}]}, "no approval"),
        ({"approvals": [{**APPROVALS[0], "user": {"login": "someone"}}]}, "no approval"),
        ({"approvals": [{**APPROVALS[0], "environments": [{"name": "pypi"}]}]}, "no approval"),
    ],
)
def test_the_gate_fails_closed(overrides: dict, refusal: str) -> None:
    with pytest.raises(PROMOTE.Refused) as raised:
        _gate(**overrides)
    assert refusal in raised.value.headline


def test_gate_cli_refuses_an_unreadable_api_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name, value in (
        ("environment.json", ENVIRONMENT),
        ("policies.json", None),  # the workflow writes `null` when a read fails
        ("approvals.json", APPROVALS),
    ):
        (tmp_path / name).write_text(json.dumps(value))
    summary = tmp_path / "summary.md"
    argv = [
        "gate",
        "--environment-json",
        str(tmp_path / "environment.json"),
        "--branch-policies-json",
        str(tmp_path / "policies.json"),
        "--approvals-json",
        str(tmp_path / "approvals.json"),
        "--operator",
        OPERATOR,
        "--actor",
        OPERATOR,
        "--ref",
        "refs/heads/main",
    ]
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    assert PROMOTE.main(argv) == 1
    assert "### promote-stable refused" in summary.read_text()
    (tmp_path / "policies.json").write_text(json.dumps(BRANCH_POLICIES))
    assert PROMOTE.main(argv) == 0
    assert "| environment |" in summary.read_text()


# ---- the soak ------------------------------------------------------------------------------

PUBLISHED = datetime(2026, 12, 16, 21, 18, tzinfo=UTC)


def _release(**changes: object) -> dict:
    release = {
        "tag_name": "v0.49.8",
        "draft": False,
        "prerelease": False,
        "published_at": "2026-12-16T21:18:00Z",
    }
    release.update(changes)
    return release


@pytest.mark.parametrize("age", [timedelta(days=7), timedelta(days=7, hours=1), timedelta(days=30)])
def test_a_soaked_release_passes(age: timedelta) -> None:
    lines = PROMOTE.check_soak(release=_release(), tag="v0.49.8", now=PUBLISHED + age)
    assert f"| soak | {age.days} days (minimum 7) |" in lines


@pytest.mark.parametrize(
    "age", [timedelta(0), timedelta(days=6, hours=23, minutes=59), timedelta(days=-1)]
)
def test_a_young_release_is_refused_without_a_waiver(age: timedelta) -> None:
    with pytest.raises(PROMOTE.Refused) as raised:
        PROMOTE.check_soak(release=_release(), tag="v0.49.8", now=PUBLISHED + age, waiver="  ")
    assert "stable needs 7 days" in raised.value.headline
    assert "2026-12-23T21:18:00+00:00" in raised.value.detail


def test_a_waiver_promotes_early_and_is_recorded() -> None:
    lines = PROMOTE.check_soak(
        release=_release(),
        tag="v0.49.8",
        now=PUBLISHED + timedelta(days=2, hours=3),
        waiver="fix release for\n bh-xxxx | cannot wait",
    )
    assert lines[-1] == (
        "| soak | WAIVED at 2d 3h (minimum 7 days): fix release for bh-xxxx \\| cannot wait |"
    )


@pytest.mark.parametrize("waiver", ["--hotfix", "-x", "--waiver=again"])
def test_soak_cli_takes_a_waiver_that_starts_with_a_dash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, waiver: str
) -> None:
    # The workflow passes `--waiver="${WAIVER}"` as ONE token; `--waiver "${WAIVER}"` would hand
    # argparse a reason starting with `-` (and without a space) as an option, and the step would
    # error instead of recording the waiver.
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    (tmp_path / "release.json").write_text(json.dumps(_release()))
    argv = ["soak", "--release-json", str(tmp_path / "release.json"), "--tag", "v0.49.8"]
    argv += ["--now", (PUBLISHED + timedelta(days=1)).isoformat()]
    assert PROMOTE.main([*argv, f"--waiver={waiver}"]) == 0
    with pytest.raises(SystemExit):
        PROMOTE.main([*argv, "--waiver", waiver])


@pytest.mark.parametrize(
    ("release", "refusal"),
    [
        (None, "never released"),
        (_release(tag_name="v0.49.7"), "never released"),
        (_release(draft=True), "draft or a pre-release"),
        (_release(prerelease=True), "draft or a pre-release"),
        (_release(published_at=None), "not published"),
        (_release(published_at="2026-12-16T21:18:00"), "unreadable"),
    ],
)
def test_an_unreleased_version_is_refused_even_with_a_waiver(release: object, refusal: str) -> None:
    with pytest.raises(PROMOTE.Refused) as raised:
        PROMOTE.check_soak(
            release=release, tag="v0.49.8", now=PUBLISHED + timedelta(days=30), waiver="seed"
        )
    assert refusal in raised.value.headline


# ---- the fast-forward, on a scratch repository ---------------------------------------------


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        [
            "git",
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.invalid",
            "-c",
            "commit.gpgSign=false",
            "-c",
            "tag.gpgSign=false",
            "-C",
            str(repo),
            *args,
        ],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _commit(repo: Path, name: str) -> str:
    (repo / name).write_text(name)
    _git(repo, "add", name)
    _git(repo, "commit", "-qm", name)
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture
def scratch(tmp_path: Path) -> tuple[Path, Path, dict[str, str]]:
    """A bare scratch origin and a clone: v1 <- v2 on main, stable at v1, v3 off v1 (a fork)."""
    origin = tmp_path / "origin.git"
    _git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    work = tmp_path / "work"
    _git(tmp_path, "init", "-q", "-b", "main", str(work))
    _git(work, "remote", "add", "origin", str(origin))
    shas = {"v1": _commit(work, "one")}
    _git(work, "tag", "-a", "v0.1.0", "-m", "v0.1.0")
    shas["v2"] = _commit(work, "two")
    _git(work, "tag", "-a", "v0.2.0", "-m", "v0.2.0")
    _git(work, "tag", "v0.2.1")  # lightweight, at the same commit
    _git(work, "checkout", "-q", "-b", "fork", shas["v1"])
    shas["v3"] = _commit(work, "fork")
    _git(work, "tag", "-a", "v0.3.0", "-m", "v0.3.0")
    _git(work, "push", "-q", "origin", "main", "fork", "--tags")
    _git(work, "push", "-q", "origin", f"{shas['v1']}:refs/heads/stable")
    # The runner's checkout: a fresh clone that has not fetched the tags under test.
    runner = tmp_path / "runner"
    _git(tmp_path, "clone", "-q", "--no-tags", str(origin), str(runner))
    return origin, runner, shas


def _stable(origin: Path) -> str:
    return _git(origin, "rev-parse", "refs/heads/stable")


def test_promotion_fast_forwards_stable_and_a_repeat_is_a_no_op(scratch) -> None:
    origin, runner, shas = scratch
    lines = PROMOTE.promote(runner, "origin", "v0.2.0")
    assert _stable(origin) == shas["v2"]
    assert lines[-1] == f"| result | promoted stable: `{shas['v1']}` -> `{shas['v2']}` (v0.2.0) |"

    again = PROMOTE.promote(runner, "origin", "v0.2.0")
    assert again[-1].startswith("| result | no-op: stable already at v0.2.0")
    assert _stable(origin) == shas["v2"]


def test_a_non_fast_forward_is_refused_and_stable_does_not_move(scratch) -> None:
    origin, runner, shas = scratch
    PROMOTE.promote(runner, "origin", "v0.2.0")
    with pytest.raises(PROMOTE.Refused, match="not a fast-forward"):
        PROMOTE.promote(runner, "origin", "v0.3.0")  # a fork of the old stable
    with pytest.raises(PROMOTE.Refused, match="not a fast-forward"):
        PROMOTE.promote(runner, "origin", "v0.1.0")  # a rewind
    assert _stable(origin) == shas["v2"]


@pytest.mark.parametrize(
    ("tag", "refusal"),
    [
        ("v0.9.9", "never released"),
        ("v0.2.1", "lightweight"),
        ("v0.2.0\nv0.3.0", "not a release tag"),
        ("main", "not a release tag"),
    ],
)
def test_an_unreleased_or_lightweight_tag_is_refused(scratch, tag: str, refusal: str) -> None:
    origin, runner, shas = scratch
    with pytest.raises(PROMOTE.Refused, match=refusal):
        PROMOTE.promote(runner, "origin", tag)
    assert _stable(origin) == shas["v1"]


def test_a_missing_stable_is_refused_not_created(scratch) -> None:
    origin, runner, _ = scratch
    _git(origin, "update-ref", "-d", "refs/heads/stable")
    with pytest.raises(PROMOTE.Refused, match="does not exist"):
        PROMOTE.promote(runner, "origin", "v0.2.0")
    assert _git(origin, "for-each-ref", "refs/heads/stable") == ""


def test_remote_sha_matches_the_exact_ref_not_a_decoy_with_the_same_tail(scratch) -> None:
    # `git ls-remote origin refs/heads/stable` matches by tail, so these decoys are listed too,
    # and `refs/heads/a/...` sorts BEFORE `refs/heads/stable`.
    origin, runner, shas = scratch
    _git(origin, "update-ref", "refs/heads/a/refs/heads/stable", shas["v3"])
    _git(origin, "update-ref", "refs/tags/x/refs/heads/stable", shas["v2"])
    listed = _git(runner, "ls-remote", "origin", "refs/heads/stable").splitlines()
    assert listed[0].endswith("\trefs/heads/a/refs/heads/stable")  # the decoy really sorts first
    assert PROMOTE._remote_sha(runner, "origin", "refs/heads/stable") == shas["v1"]

    # The fork tip (v3) is the decoy's value: read naively, v0.3.0 would look like a no-op and
    # v0.2.0 like a rewind. Read exactly, v0.2.0 fast-forwards the real `stable`.
    PROMOTE.promote(runner, "origin", "v0.2.0")
    assert _stable(origin) == shas["v2"]
    assert _git(origin, "rev-parse", "refs/heads/a/refs/heads/stable") == shas["v3"]


def test_remote_sha_is_none_when_only_decoys_match(scratch) -> None:
    origin, runner, shas = scratch
    _git(origin, "update-ref", "refs/heads/a/refs/heads/stable", shas["v1"])
    _git(origin, "update-ref", "-d", "refs/heads/stable")
    assert PROMOTE._remote_sha(runner, "origin", "refs/heads/stable") is None
    with pytest.raises(PROMOTE.Refused, match="does not exist"):
        PROMOTE.promote(runner, "origin", "v0.2.0")
    assert _git(origin, "for-each-ref", "refs/heads/stable") == ""


def test_remote_sha_of_an_annotated_tag_is_the_tag_object_not_the_peeled_commit(scratch) -> None:
    origin, runner, shas = scratch
    tag_object = _git(origin, "rev-parse", "refs/tags/v0.2.0")
    assert tag_object != shas["v2"]
    assert PROMOTE._remote_sha(runner, "origin", "refs/tags/v0.2.0") == tag_object


def test_dry_run_and_tag_check_push_nothing(scratch) -> None:
    origin, runner, shas = scratch
    lines = PROMOTE.promote(runner, "origin", "v0.2.0", dry_run=True)
    assert lines[-1].startswith("| result | dry run: would fast-forward stable to v0.2.0")
    assert PROMOTE.main(["tag", "--repo", str(runner), "--tag", "v0.2.0"]) == 0
    assert _stable(origin) == shas["v1"]


# ---- the workflow --------------------------------------------------------------------------


@pytest.fixture(scope="module")
def workflow() -> dict:
    return YAML(typ="safe").load(WORKFLOW)


@pytest.mark.reads_repo(paths=[".github/workflows/promote-stable.yml"])
def test_only_the_operator_can_trigger_it(workflow: dict) -> None:
    triggers = workflow["on"]
    # No repository_dispatch: no token-only path THROUGH THIS WORKFLOW. (A direct push to
    # `stable` is not stopped here; `stable` has no ruleset, an open operator decision.)
    assert set(triggers) == {"workflow_dispatch"}
    assert set(triggers["workflow_dispatch"]["inputs"]) == {"version", "soak_waiver"}
    job = workflow["jobs"]["promote"]
    assert job["environment"]["name"] == PROMOTE.ENVIRONMENT
    assert job["permissions"] == {"contents": "write", "actions": "read"}


@pytest.mark.reads_repo(paths=[".github/workflows/promote-stable.yml"])
def test_every_check_runs_before_the_push_and_the_gate_runs_first(workflow: dict) -> None:
    runs = [str(step.get("run", "")) for step in workflow["jobs"]["promote"]["steps"]]
    order = [
        "scripts/promote-stable.py gate",
        "scripts/promote-stable.py tag",
        "https://pypi.org/pypi/",
        "scripts/promote-stable.py soak",
        'scripts/check-channel-toolchain.py --ref "${TAG}" --channel stable --verify-bh',
        "scripts/promote-stable.py promote",
    ]
    positions = [next(i for i, run in enumerate(runs) if marker in run) for marker in order]
    assert positions == sorted(positions) and len(set(positions)) == len(positions)
    assert f"vars.{PROMOTE.OPERATOR_VARIABLE}" in WORKFLOW.read_text()
    text = "\n".join(
        line for run in runs for line in run.splitlines() if not line.lstrip().startswith("#")
    )
    assert "--force" not in text and "git push" not in text  # only promote-stable.py pushes
    # The waiver goes as one `--waiver=VALUE` token (see test_soak_cli_takes_a_waiver_...).
    assert '--waiver="${WAIVER}"' in text and '--waiver "${WAIVER}"' not in text
    # Dispatch inputs reach scripts through env, never interpolated into a script body.
    assert not re.search(r"\$\{\{\s*(inputs|github\.event)\.", text)
