"""First-party oracle effect dumpers (bh-4bq1ed).

Unit cases use temp dirs and the in-process fake services. The real-``bh`` cases (``config set``,
``work claim``) spawn the installed ``bh`` against a World-built fixture and run only inside
``scripts/hermetic.sh``.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import httpx
import pytest

from harness import beads
from harness import oracle_cases as oc
from harness import oracle_effects as fx
from harness.beads_service_fake import FakeBeadsService
from harness.fake_hq_service import FakeHqService
from harness.hive import make_hive

FENCED = pytest.mark.skipif(
    os.environ.get("BH_HERMETIC_FENCE") != "1", reason="drives real bh/bd: fenced runs only"
)


def _git(repo, *args):
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


# --- config layers -----------------------------------------------------------------------------


def test_config_layers_are_parsed_sorted_and_absent_is_marked(tmp_path):
    host = tmp_path / "config.yaml"
    host.write_text("b: 2\na: [x, y]\n")
    dump = fx.config_layers_dump({"host": host, "fleet": tmp_path / "fleet.yaml"})
    first = dump()
    assert json.loads(first) == {"fleet": fx.ABSENT, "host": {"a": ["x", "y"], "b": 2}}
    host.write_text("# comment\na: [x, y]\nb: 2\n")  # re-ordered and commented: not an effect
    assert dump() == first
    host.write_text("a: [x, y]\nb: 3\n")
    assert dump() != first


def test_scrub_and_normalizers_are_applied_by_name(tmp_path):
    host = tmp_path / "config.yaml"
    host.write_text(f"root: {tmp_path}/x\nat: 2026-01-02T03:04:05Z\n")
    out = fx.config_layers_dump({"host": host}, scrub={str(tmp_path): "<TMP>"})()
    assert "<TMP>/x" in out and "<TIMESTAMP>" in out and str(tmp_path) not in out


# --- git ---------------------------------------------------------------------------------------


def _repo(tmp_path, name="r"):
    repo = tmp_path / name
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.name", "T")
    _git(repo, "config", "user.email", "t@x")
    (repo / "f").write_text("1")
    _git(repo, "add", "f")
    _git(repo, "commit", "-qm", "chore: init")
    return repo


def test_git_dump_sees_refs_worktrees_and_per_worktree_identity(tmp_path):
    repo = _repo(tmp_path)
    scrub = {str(tmp_path): "<TMP>"}
    dump = fx.git_dump(repo, scrub=scrub)
    before = dump()
    wt = tmp_path / "wt"
    _git(repo, "worktree", "add", "-q", "-b", "wt/bead/x", str(wt))
    _git(repo, "config", "extensions.worktreeConfig", "true")
    _git(wt, "config", "--worktree", "user.name", "Dev One")
    _git(wt, "config", "--worktree", "user.signingkey", str(tmp_path / "key"))
    after = dump()
    assert before != after
    report = json.loads(after)
    assert [r[0] for r in report["refs"]] == ["refs/heads/main", "refs/heads/wt/bead/x"]
    paths = {w["path"]: w for w in report["worktrees"]}
    assert set(paths) == {"<TMP>/r", "<TMP>/wt"}
    assert paths["<TMP>/wt"]["head"] == "refs/heads/wt/bead/x"
    assert ["worktree", "user.name", "Dev One"] in paths["<TMP>/wt"]["identity"]
    assert ["worktree", "user.signingkey", "<TMP>/key"] in paths["<TMP>/wt"]["identity"]
    assert all(len(h) != 40 for r in report["refs"] for h in r[2:3])  # object ids are masked


def test_git_dump_masks_hashes_so_two_repos_with_the_same_history_match(tmp_path):
    a, b = _repo(tmp_path, "a"), _repo(tmp_path, "b")
    one = fx.git_dump(a, scrub={str(a): "<R>"})()
    two = fx.git_dump(b, scrub={str(b): "<R>"})()
    assert one == two


# --- request logs ------------------------------------------------------------------------------


def _hq_with_traffic():
    service = FakeHqService(lambda: 1000.0)
    client = httpx.Client(transport=service.transport(), base_url="http://hq.test")
    client.get("/v0/hive/config?x=1")
    client.post("/v0/hive/incarnations", json={"principal": "p", "epoch": 3})
    return service


def test_hq_request_log_is_ordered_signed_and_verifiable():
    dump = fx.signed_request_log(_hq_with_traffic())
    text = dump()
    assert text == dump()
    rows = json.loads(text.rpartition("signature: ")[0])
    assert [r["method"] for r in rows] == ["GET", "POST"]
    assert rows[1]["body"] == {"principal": "p", "epoch": 3}
    assert fx.verify_request_log(text)
    assert not fx.verify_request_log(text.replace('"epoch": 3', '"epoch": 4'))
    assert not fx.verify_request_log(text.rpartition("signature: ")[0])


def test_request_log_signature_is_deterministic_across_services():
    assert (
        fx.signed_request_log(_hq_with_traffic())() == fx.signed_request_log(_hq_with_traffic())()
    )


def test_beads_service_log_skips_negotiation_and_drops_volatile_keys():
    class Bd:
        issues: dict = {}

    service = FakeBeadsService(Bd())
    client = httpx.Client(transport=httpx.MockTransport(service.handle), base_url="http://bd.test")
    client.get("/healthz")
    client.get("/v0/beads/context")
    client.post("/v0/beads/dependencies:add", json={"edges": [], "updated_at": "now", "nonce": "n"})
    text = fx.signed_request_log(
        service, skip_paths=["/healthz", "/v0/beads/context"], drop_keys=["nonce"]
    )()
    rows = json.loads(text.rpartition("signature: ")[0])
    assert [r["path"] for r in rows] == ["/v0/beads/dependencies:add"]
    assert rows[0]["body"] == {"edges": []}


def test_compose_headers_every_section_in_name_order(tmp_path):
    out = fx.compose(b=lambda: "2\n", a=lambda: "1\n")()
    assert out == "== a ==\n1\n== b ==\n2\n"


# --- real bd store -----------------------------------------------------------------------------


@FENCED
def test_beads_dump_covers_deps_labels_comments_gates_and_is_stable(world):
    hive = make_hive(world)
    repo = hive.main
    a = beads.create(repo, "alpha")
    b = beads.create(repo, "beta")
    beads.dep_add(repo, a, b)
    beads.bd("label", "add", a, "x", cwd=repo, capture=True)
    beads.bd("comments", "add", a, "hello", cwd=repo, capture=True)
    beads.bd("create", "gate-one", "--type", "gate", cwd=repo, capture=True)
    dump = fx.beads_dump(repo)
    first = dump()
    assert dump() == first
    report = json.loads(first)
    alpha = report["beads"]["bead-1"]
    assert alpha["title"] == "alpha" and alpha["labels"] == ["x"]
    assert alpha["dependencies"] == [["bead-1", "blocks", "bead-2"]]
    assert alpha["comments"] == [{"author": "Human Dev", "text": "hello"}]
    assert "created_at" not in alpha and a not in first and b not in first
    assert [g["title"] for g in report["gates"]] == ["gate-one"]
    beads.bd("comments", "add", a, "again", cwd=repo, capture=True)
    assert dump() != first


# --- acceptance: a port that prints the right stdout but skips the effect ----------------------


def _bh():
    return Path(sys.executable).parent / "bh"


def _canned(real_stdout):
    """The 'port': prints exactly what the real command printed and does nothing."""

    def run(args):
        return oc.CommandResult(0, real_stdout, "")

    return run


@FENCED
def test_config_set_effects_catch_a_port_that_skips_the_write(tmp_path, world, monkeypatch):
    monkeypatch.setenv("BH_SKIP_SETUP_CHECK", "1")
    real = oc.subprocess_runner([str(_bh())], env=dict(os.environ))
    layers = {"host": world.cfg_path, "fleet": world.cfg_path.parent / "fleet.yaml"}
    scrub = {str(world.tmp): "<WORLD>"}
    dumper = fx.config_layers_dump(layers, scrub=scrub)
    original = world.cfg_path.read_text()
    root = tmp_path / "corpus"

    case = oc.record_case(
        root,
        name="set",
        operation="config.set",
        args=["config", "set", "otel.enabled", "true"],
        runner=real,
        normalizers=["worktree-path", "timestamp"],
        reset=lambda: world.cfg_path.write_text(original),
        effects_dumper=dumper,
    )
    assert "otel" in case.effects and case.effects == dumper()
    folder = root / "config.set"

    world.cfg_path.write_text(original)
    assert oc.replay_case(folder, "set", real, effects_dumper=dumper).ok

    world.cfg_path.write_text(original)
    report = oc.replay_case(folder, "set", _canned(case.stdout), effects_dumper=dumper)
    assert not report.ok
    assert any("effects differ" in p for p in report.problems)
    assert not any("stdout differs" in p for p in report.problems)  # the stdout was right


@FENCED
def test_work_claim_effects_catch_a_port_that_skips_the_claim(tmp_path, world, monkeypatch):
    monkeypatch.setenv("BH_SKIP_SETUP_CHECK", "1")
    monkeypatch.setenv("BH_DEV", "dev/oracle")
    hive = make_hive(world)
    bead = beads.create(hive.main, "claimable")
    env = dict(os.environ)
    real = oc.subprocess_runner([str(_bh())], env=env, cwd=hive.main)
    scrub = {str(world.tmp): "<WORLD>", bead: "<BEAD>"}
    dumper = fx.compose(
        beads=fx.beads_dump(hive.main, scrub=scrub),
        git=fx.git_dump(hive.main, scrub=scrub),
    )
    before = dumper()

    def unclaim():
        """Put the fixture back: release the claim, drop the worktree, branch and its traces."""
        for extra in ([], ["--rm"]):
            real(["work", "abandon", bead, *extra])
        beads.bd("label", "remove", bead, "review:abandoned", cwd=hive.main, capture=True)
        _git(hive.main, "branch", "-D", f"wt/bead/issue/{bead}")
        _git(hive.main, "config", "--unset", "extensions.worktreeConfig")

    root = tmp_path / "corpus"
    case = oc.record_case(
        root,
        name="claim",
        operation="work.claim",
        args=["work", "claim", bead, "--as", "dev/oracle"],
        runner=real,
        normalizers=["worktree-path", "timestamp", "revision-hash"],
        reset=unclaim,
        effects_dumper=dumper,
    )
    assert case.status == 0, case.stderr
    assert "in_progress" in case.effects and "wt/bead/issue/<BEAD>" in case.effects
    assert dumper() == case.effects  # identical across runs
    folder = root / "work.claim"

    unclaim()
    assert dumper() == before  # the reset really restores the fixture
    assert oc.replay_case(folder, "claim", real, effects_dumper=dumper).ok

    unclaim()
    report = oc.replay_case(folder, "claim", _canned(case.stdout), effects_dumper=dumper)
    assert not report.ok
    assert any("effects differ" in p for p in report.problems)
    assert not any("stdout differs" in p for p in report.problems)  # the stdout was right
