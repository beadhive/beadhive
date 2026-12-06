"""`bh hq publish-registration` — publish this incarnation's registration on its own (bh-8nla1l).

The verb exists because the only other way to publish it was the last step of
``bh host provision --push``, which first runs the whole adoption path (``git workspace update``
included). These tests pin that it needs only this host's identity, config and committed
manifest, prints its plan, and reaches none of provision's other steps. The ``hq.route: api``
end-to-end cases are in ``tests/test_hq_api_join.py``; the plan/describe rules are here, on the
Git plane, against the per-test sandboxed ``BH_HOME``.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from beadhive import config, gitworkspace, host, host_provision, hosts, hq
from beadhive.cli import app

runner = CliRunner()


def _invoke(*args: str):
    return runner.invoke(app, ["hq", "publish-registration", *args])


def _host_with_hq_clone(*, manifest: bool = True) -> str:
    host_provision._step_config_init(dry_run=False)
    hq_dir = config.hq_dir()
    (hq_dir / ".git").mkdir(parents=True, exist_ok=True)
    host_id = host.host_id()
    if manifest:
        hosts.save(
            hq_dir,
            hosts.HostManifest(
                host_id=host_id,
                label=host_id,
                os="linux",
                arch="x86_64",
                role="executor",
                identity=hosts.IdentityMechanism(kind="none"),
            ),
        )
    return host_id


class _Tripped(BaseException):
    """A tripwire no ``except Exception`` (the advisory join report's, say) can swallow."""


@pytest.fixture
def no_provision(monkeypatch):
    """Every provision step other than the publication, and the workspace plan, trip."""

    def forbidden(*_a, **_k):
        raise _Tripped("publish-registration reached a provision step")

    for name in ("provision", "_step_bead_sync", "_step_git_workspace_update", "run"):
        monkeypatch.setattr(host_provision, name, forbidden)
    monkeypatch.setattr(gitworkspace, "plan_update", forbidden)


@pytest.fixture
def published(monkeypatch):
    calls: list[tuple[Path, str]] = []

    def fake(hq_dir, host_id, *, attempts=3):
        calls.append((hq_dir, host_id))
        return hq.HostPublication(changed=True, registration="submitted")

    monkeypatch.setattr(hq, "publish_host_manifest_report", fake)
    return calls


def test_publishes_the_registration_and_nothing_else(no_provision, published):
    host_id = _host_with_hq_clone()

    result = _invoke()

    assert result.exit_code == 0, result.output
    assert published == [(config.hq_dir(), host_id)]
    assert f"{host_id} (route git)" in result.output
    assert f"publish {host_id}'s registration to HQ's remote" in result.output
    assert "✓ host manifest published" in result.output


def test_dry_run_prints_the_plan_and_publishes_nothing(no_provision, published):
    host_id = _host_with_hq_clone()

    result = _invoke("--dry-run")

    assert result.exit_code == 0, result.output
    assert published == []
    assert "DRY-RUN" in result.output and "nothing published" in result.output
    assert f"only hosts/{host_id}.yaml" in result.output
    assert "no git workspace update, bead sync, permission fix or adopt" in result.output


@pytest.mark.parametrize("dry_run", [False, True])
def test_refuses_without_a_host_identity(no_provision, published, dry_run):
    result = _invoke(*(["--dry-run"] if dry_run else []))

    assert result.exit_code == 1
    assert "config init" in result.output
    assert published == []


def test_refuses_without_an_hq_clone_on_git(no_provision, published):
    host_provision._step_config_init(dry_run=False)

    result = _invoke()

    assert result.exit_code == 1
    assert "hq clone" in result.output
    assert published == []


def test_refuses_without_a_committed_manifest(no_provision, published):
    host_id = _host_with_hq_clone(manifest=False)

    result = _invoke("--dry-run")

    assert result.exit_code == 1
    assert f"no manifest for this host ({host_id})" in result.output
    assert "host init --role <role>" in result.output
    assert published == []


def test_a_publication_error_exits_one(no_provision, monkeypatch):
    _host_with_hq_clone()

    def refuse(*_a, **_k):
        raise hq.HostPublicationError("remote moved and the retry budget ran out")

    monkeypatch.setattr(hq, "publish_host_manifest_report", refuse)

    result = _invoke()

    assert result.exit_code == 1
    assert "retry budget ran out" in result.output


def test_an_untrusted_git_publication_reads_no_hive(no_provision, published, monkeypatch):
    """On a signed (untrusted) fleet nothing about publishing a registration names a hive: every
    registry read is RECORDED (a swallowed exception could not hide one) and none happens. The
    trusted route, where the join's advisory placement report does read hives, is pinned in
    tests/test_hq_api_join.py."""
    from beadhive import hq_authority_enforce, registry

    assert not hq_authority_enforce.fleet_trusted()
    reads: list[str] = []
    for name in ("hive_dir", "resolve_hive", "all_hive_targets"):
        real = getattr(registry, name)
        monkeypatch.setattr(
            registry,
            name,
            lambda *a, _n=name, _real=real, **k: reads.append(_n) or _real(*a, **k),
        )
    _host_with_hq_clone()

    result = _invoke()

    assert result.exit_code == 0, result.output
    assert len(published) == 1
    assert reads == []


# ---- describe_publication: one wording for the verb and provision's `hq publish` step ----------


@pytest.mark.parametrize(
    ("report", "expected"),
    [
        (hq.HostPublication(True, "submitted"), ("done", "host manifest published")),
        (hq.HostPublication(False, "submitted"), ("skipped", "remote already has host manifest")),
        (hq.HostPublication(True, "published"), ("done", "registration published")),
        (
            hq.HostPublication(True, "published", joined=True),
            ("done", "the join wrote to HQ; registration published"),
        ),
        (
            hq.HostPublication(False, "not-published", "code=evidence_conflict"),
            ("skipped", "registration NOT published by this run: code=evidence_conflict"),
        ),
        (
            hq.HostPublication(True, "not-published", "no grant", joined=True),
            ("done", "the join wrote to HQ; registration NOT published by this run: no grant"),
        ),
    ],
)
def test_describe_publication(report, expected):
    assert hq.describe_publication(report) == expected


def test_the_provision_step_words_its_outcome_like_the_verb(monkeypatch):
    report = hq.HostPublication(False, "not-published", "code=evidence_conflict")
    monkeypatch.setattr(hq, "publish_host_manifest_report", lambda *_a, **_k: report)
    monkeypatch.setattr(host, "host_id", lambda: "host-a")

    step = host_provision._step_hq_publish(push=True, dry_run=False, prior=[])

    assert (step.status, step.detail) == hq.describe_publication(report)


def test_the_provision_dry_run_step_names_the_standalone_verb():
    step = host_provision._step_hq_publish(push=True, dry_run=True, prior=[])

    assert step.status == "would"
    assert "hq publish-registration" in step.detail
    assert "only this host's manifest" not in step.detail


# ---- gitworkspace.on_disk_repos: archive candidates found as git-workspace 1.10.1 finds them --


def test_on_disk_repos_matches_git_workspace_discovery(tmp_path):
    """Measured against git-workspace 1.10.1 `archive` in a scratch workspace: any depth, hidden
    directories included, `.archive/` skipped, no descent into a repo once one is found."""
    for rel in ("top", "a/b/c/d", "github/o/.github", "nested", "nested/inner", ".archive/x/y"):
        (tmp_path / rel / ".git").mkdir(parents=True)
    (tmp_path / "loose").mkdir()
    (tmp_path / "linked").symlink_to(tmp_path / "top")

    assert gitworkspace.on_disk_repos(tmp_path) == {"top", "a/b/c/d", "github/o/.github", "nested"}
    assert gitworkspace.on_disk_repos(tmp_path / "missing") == set()


def test_lockfile_repo_paths_refuses_an_unreadable_lockfile(tmp_path):
    lock = tmp_path / "workspace-lock.toml"
    lock.write_text('[[repo]]\npath = "github/o/r"\nurl = "x"\n[[repo]]\nurl = "no-path"\n')
    assert gitworkspace.lockfile_repo_paths(lock) == {"github/o/r"}
    lock.write_text("not = [toml")
    with pytest.raises(ValueError, match="unreadable workspace lockfile"):
        gitworkspace.lockfile_repo_paths(lock)
    with pytest.raises(ValueError):
        gitworkspace.lockfile_repo_paths(tmp_path / "absent.toml")
