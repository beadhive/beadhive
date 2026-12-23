"""The release verbs under ``release-exact`` (bh-9booql; trust ADR Amendment RX, RX.3-RX.7).

``bh release preflight``'s release-exact read, the bump-parent check's config-only relaxation,
``just remote-attest`` (:func:`release.attest_remote`) and ``just bump``'s bump-tree gate
(:func:`release.bump_tree_gate`), on ``test_release_flow``'s real registered hive.  The remote
half is the fake :class:`ReleaseDispatch` or a planted read filter; nothing is dispatched to a
real service and no gate really runs (``worktree.clean_checkout`` records a verdict instead).

| Check | Expected | Tests |
|---|---|---|
| All release keys accepted remotely for the HEAD tree | preflight passes without the local
  hour | ``test_preflight_passes_on_release_exact_attestations_*`` |
| One key red, advisory or unaccepted | that key runs locally; preflight passes only when green |
  ``test_remote_attest_runs_only_*``, ``test_preflight_passes_on_a_mix_*``,
  ``test_remote_attest_a_key_not_accepted_runs_locally`` |
| Expired TTL or removed pin before the bump | preflight refuses and names the key |
  ``test_preflight_refuses_and_names_a_key_that_does_not_reverify`` |
| Remote result in the local ledger or marker | none written |
  ``test_remote_attest_runs_only_*``, ``test_the_bump_tree_gate_*`` |
| Pre-push hook / ``just release`` push gate | still local, still column finish |
  ``test_await_preview_and_the_push_hook_never_read_release_exact`` |
| release-exact not configured | ``bh release attest`` and preflight unchanged |
  ``test_unconfigured_*`` |
"""

from __future__ import annotations

import subprocess
import sys

import pytest
from tests.test_release_flow import (
    GATE_CMD,
    _fire,
    _git,
    _marker,
    _minted_host_identity,
    _preflight,
    _run,
    _seed_then_bump,
    hive,
)

from beadhive import prepush, release, selective_validation, validation_ledger, worktree
from beadhive.modules.work.domain.landing_boundary import release_label

_FIXTURES = (hive, _minted_host_identity)

EXACT = "release-exact"
REPOSITORY = "example/example"
URL = f"https://github.com/{REPOSITORY}/actions/runs/4242"


def _keys(hive) -> None:
    hive["entry"]["work"]["gate"] = {"model": "keys"}
    hive["entry"]["work"]["attest"] = {
        "drift_check": "true",
        "keys": [
            {"name": "unit", "cmd": "just attest-unit"},
            {"name": "docs", "cmd": "just attest-docs"},
        ],
    }


def _config(monkeypatch, *, configured: bool, accepted: bool) -> None:
    monkeypatch.setattr(selective_validation, "release_exact_configured", lambda *a: configured)
    monkeypatch.setattr(selective_validation, "release_exact_accepted", lambda *a: accepted)


class _Hit:
    class entry:  # noqa: N801 -- a planted TrustReport stand-in
        name = "gh-m"
        type = "gh-actions"

    class binding:  # noqa: N801
        run_id = 4242
        repository = REPOSITORY


class _Reuse:
    def __init__(self, hits, boundary=EXACT) -> None:
        self.hits = hits
        self.boundary = boundary
        self.looked: list[str] = []

    def lookup(self, key, cmd_hash, tree):
        self.looked.append(key)
        return self.hits.get(key)


def _reuse(monkeypatch, hits) -> list:
    """The boundary read filter, planted: ``hits`` answers at ``release-exact`` for a caller that
    names R; every call is recorded as ``(phase, release_commit)``."""
    calls: list = []
    reuse = _Reuse(hits)

    def fake(entry, cfg, phase, target_ref, candidate=None, **kw):
        calls.append((phase, kw.get("release_commit")))
        return reuse if kw.get("release_commit") else None

    monkeypatch.setattr(selective_validation, "_attested_reuse", fake)
    return calls


def _checkout(monkeypatch, rc: int = 0, *, red: tuple[str, ...] = ()) -> list[str]:
    """``clean_checkout`` records a verdict for the command instead of running it."""
    ran: list[str] = []

    def fake(entry, rev, cmd, cfg=None, reuse=False, **_kw):
        ran.append(cmd)
        code = 1 if any(cmd.endswith(name) for name in red) else rc
        validation_ledger.record(entry, rev, cmd, code)
        return code

    monkeypatch.setattr(worktree, "clean_checkout", fake)
    return ran


def _no_gate(monkeypatch) -> None:
    monkeypatch.setattr(
        worktree, "clean_checkout", lambda *a, **k: pytest.fail("a gate ran locally")
    )


def _record(hive, name: str, rc: int = 0, rev: str | None = None) -> None:
    validation_ledger.record(hive["entry"], rev or hive["sha"], f"just attest-{name}", rc)


# ---- the preflight's release-exact read (RX.3 steps 3-4) -------------------------------------


def test_preflight_passes_on_release_exact_attestations_without_a_local_run(hive, monkeypatch):
    _keys(hive)
    _config(monkeypatch, configured=True, accepted=True)
    calls = _reuse(monkeypatch, {"unit": _Hit(), "docs": _Hit()})
    _no_gate(monkeypatch)

    res = _preflight(hive)

    assert res.exit_code == 0, res.output
    assert "release-exact read" in res.output and f"R {hive['sha'][:12]}" in res.output
    assert f"✓ unit: release-exact attestation (gh-m run 4242 {URL})" in res.output
    assert f"✓ docs: release-exact attestation (gh-m run 4242 {URL})" in res.output
    assert calls == [("release", hive["sha"])]


def test_preflight_passes_on_a_mix_of_local_and_remote_proof(hive, monkeypatch):
    _keys(hive)
    _config(monkeypatch, configured=True, accepted=True)
    _record(hive, "docs")
    _reuse(monkeypatch, {"unit": _Hit()})

    res = _preflight(hive)

    assert res.exit_code == 0, res.output
    assert "✓ docs: local current verdict" in res.output
    assert "✓ unit: release-exact attestation" in res.output


def test_preflight_refuses_and_names_a_key_that_does_not_reverify(hive, monkeypatch):
    """An expired TTL or a pin removed before the bump: the read filter's re-verification at use
    finds nothing, so the key has no proof, and the refusal names it."""
    _keys(hive)
    _config(monkeypatch, configured=True, accepted=True)
    _reuse(monkeypatch, {"docs": _Hit()})  # unit's attestation no longer re-verifies

    res = _preflight(hive)

    assert res.exit_code == 1
    assert "THE BUMP IS REFUSED" in res.output and "without proof: unit" in res.output
    assert "✗ unit: no local verdict, and no release-exact attestation" in res.output


def test_preflight_refuses_a_local_red_even_with_a_remote_green(hive, monkeypatch):
    _keys(hive)
    _config(monkeypatch, configured=True, accepted=True)
    _record(hive, "unit", rc=1)
    _reuse(monkeypatch, {"unit": _Hit(), "docs": _Hit()})

    res = _preflight(hive)

    assert res.exit_code == 1 and "without proof: unit" in res.output
    assert "✗ unit: local current verdict is not green" in res.output


def test_preflight_off_the_tip_reads_the_local_ledger_only(hive, monkeypatch):
    _keys(hive)
    _config(monkeypatch, configured=True, accepted=True)
    calls = _reuse(monkeypatch, {"unit": _Hit(), "docs": _Hit()})
    repo = hive["repo"]
    (repo / "later.txt").write_text("later\n")
    _git("add", "-A", cwd=repo)
    _git("commit", "-qm", "feat: later", cwd=repo)  # main moved past R

    res = _preflight(hive)  # asks about the old commit

    assert res.exit_code == 1
    assert "is not the tip of main" in res.output
    assert all(release_commit is None for _phase, release_commit in calls)


# ---- release-exact not configured: today's verbs, byte for byte -----------------------------


@pytest.mark.parametrize("green", [False, True])
def test_unconfigured_preflight_is_todays(hive, monkeypatch, green):
    _keys(hive)

    def boom(*_a, **_k):
        pytest.fail("read past the config while release-exact is configured nowhere")

    monkeypatch.setattr(selective_validation, "hive_trust_settings", boom)
    monkeypatch.setattr(selective_validation, "_attested_reuse", boom)
    if green:
        _record(hive, "unit")
        _record(hive, "docs")
    today = release._check_release(hive["sha"], "mr", GATE_CMD, "THE BUMP IS REFUSED")
    preflight = release._check_release(
        hive["sha"], "mr", GATE_CMD, "THE BUMP IS REFUSED", release_exact=True
    )
    assert preflight == today
    res = _preflight(hive)
    assert res.exit_code == (0 if green else 1)
    assert today[1] in res.output and "release-exact" not in res.output


def test_unconfigured_bump_parent_check_refuses_as_today(hive, monkeypatch):
    _keys(hive)
    _no_gate(monkeypatch)
    _seed_then_bump(hive)

    res = _run(hive, "attest", "--if-needed", "--gate", GATE_CMD)

    assert res.exit_code == 1
    assert "release metadata bump parent has no green release profile" in res.output
    assert "release-exact" not in res.output


def test_unconfigured_remote_attest_refuses_and_dispatches_nothing(hive, monkeypatch, capsys):
    _keys(hive)
    monkeypatch.setattr(
        selective_validation, "dispatch_release", lambda *a, **k: pytest.fail("dispatched")
    )
    assert release.attest_remote(hive["sha"], "mr", GATE_CMD) == release.REFUSED
    err = capsys.readouterr().err
    assert "nothing dispatched" in err and "shadow_at or accept_at" in err


def test_unconfigured_bump_tree_gate_is_silent_and_leaves_todays_line(hive, monkeypatch, capsys):
    _keys(hive)
    _intercept(monkeypatch, [], fail=True)
    assert release.bump_tree_gate("mr", GATE_CMD, remote_argv=["x"]) == (
        release.BUMP_GATE_NOT_TAKEN
    )
    out = capsys.readouterr()
    assert out.out == "" and out.err == ""
    assert not _marker(hive).exists()


# ---- finish stays finish: await, preview and the push hook (RX.4) -----------------------------


def test_await_preview_and_the_push_hook_never_read_release_exact(hive, monkeypatch):
    """With the config accepting release-exact and an attestation that would satisfy every key,
    only the preflight passes; ``await``, ``preview`` and the pre-push hook's check read the local
    ledger at ``finish`` and refuse, and none of them hands R to the predicate."""
    _keys(hive)
    _config(monkeypatch, configured=True, accepted=True)
    calls = _reuse(monkeypatch, {"unit": _Hit(), "docs": _Hit()})
    asked: list = []
    real = selective_validation.attested_green

    def spy(entry, cfg, rev, phase, **kw):
        asked.append((phase, kw.get("release_commit")))
        return real(entry, cfg, rev, phase, **kw)

    monkeypatch.setattr(selective_validation, "attested_green", spy)

    aw = _run(hive, "await", hive["sha"], "--gate", GATE_CMD, "--timeout", "0", "--poll", "0")
    prev = _run(hive, "preview", hive["sha"], "--gate", GATE_CMD)
    hook = prepush.check_push_main(hive["sha"], hive_id="mr", gate_cmd=GATE_CMD)

    assert aw.exit_code == 1
    assert "attested green" not in prev.output
    assert hook[0] is False
    assert asked and all(release_commit is None for _phase, release_commit in asked)
    assert all(release_commit is None for _phase, release_commit in calls)
    assert _preflight(hive).exit_code == 0  # the one reader of release-exact


# ---- the bump-parent check under release-exact (RX.5): config only -----------------------------


@pytest.mark.parametrize("parent_unit", [True, False], ids=["unit-at-r", "nothing-at-r"])
def test_accepted_bump_parent_check_runs_every_key_without_a_local_source_on_b(
    hive, monkeypatch, parent_unit
):
    _keys(hive)
    _config(monkeypatch, configured=True, accepted=True)
    calls = _reuse(monkeypatch, {"unit": _Hit(), "docs": _Hit()})
    bumped = _seed_then_bump(hive)
    parent = _git("rev-parse", f"{bumped}^", cwd=hive["repo"])
    if parent_unit:
        _record(hive, "unit", rev=parent)  # R's local verdict for unit: it carries to B
    ran = _checkout(monkeypatch)

    res = _run(hive, "attest", "--if-needed", "--gate", GATE_CMD)

    assert res.exit_code == 0, res.output
    assert "refusing carry-forward" not in res.output
    assert "release-exact is accepted for this hive" in res.output
    expected = ["just attest-docs"] if parent_unit else ["just attest-docs", "just attest-unit"]
    assert sorted(ran) == expected
    assert all(release_commit is None for _phase, release_commit in calls)  # no remote read


# ---- just remote-attest (RX.3 steps 1-2) -------------------------------------------------------


def _dispatched(monkeypatch, accepted=("unit",)) -> list:
    seen: list = []

    def fake(entry, cfg, *, commit, repo_path=None):
        seen.append(commit)
        return selective_validation.ReleaseDispatch(
            keys=("unit", "docs"),
            accepted=frozenset(accepted),
            sent=(f"refs/heads/validate/{release_label(commit)}-{commit[:12]}",),
        )

    monkeypatch.setattr(selective_validation, "dispatch_release", fake)
    return seen


def test_remote_attest_runs_only_the_unaccepted_keys_and_writes_no_remote_record(
    hive, monkeypatch, capsys
):
    _keys(hive)
    _config(monkeypatch, configured=True, accepted=True)
    seen = _dispatched(monkeypatch)
    calls = _reuse(monkeypatch, {"unit": _Hit()})
    ran = _checkout(monkeypatch)

    assert release.attest_remote(hive["sha"], "mr", GATE_CMD) == 0
    out = capsys.readouterr().out

    assert seen == [hive["sha"]] and ran == ["just attest-docs"]
    assert "1 of 2 release key(s) attested remotely" in out and "unit" in out
    assert "has a proof (1 remote, 1 local)" in out
    assert "attested green" not in out  # never the local line
    assert calls == [("release", hive["sha"])]  # the local half reuses unit from R's record
    tree = validation_ledger.tree_of(hive["entry"], hive["sha"])
    unit = validation_ledger.key_verdicts(
        hive["entry"], tree, selective_validation.required_keys(hive["entry"], {}, "release")
    )
    assert unit["unit"].state == validation_ledger.KeyVerdictState.ABSENT
    assert validation_ledger.verdict(hive["entry"], hive["sha"], GATE_CMD) is None
    assert not _marker(hive).exists()


def test_remote_attest_a_key_not_accepted_runs_locally(hive, monkeypatch, capsys):
    _keys(hive)
    _config(monkeypatch, configured=True, accepted=True)
    _dispatched(monkeypatch, accepted=())  # unit came back red or advisory
    _reuse(monkeypatch, {})
    ran = _checkout(monkeypatch)

    assert release.attest_remote(hive["sha"], "mr", GATE_CMD) == 0
    assert sorted(ran) == ["just attest-docs", "just attest-unit"]
    assert "0 of 2 release key(s) attested remotely" in capsys.readouterr().out


def test_remote_attest_a_local_red_refuses_and_names_it(hive, monkeypatch, capsys):
    _keys(hive)
    _config(monkeypatch, configured=True, accepted=True)
    _dispatched(monkeypatch, accepted=())
    _reuse(monkeypatch, {})
    _checkout(monkeypatch, red=("docs",))

    assert release.attest_remote(hive["sha"], "mr", GATE_CMD) == release.REFUSED
    assert "still need local evidence" in capsys.readouterr().err


def test_remote_attest_in_shadow_runs_every_key_locally_and_names_no_r(hive, monkeypatch):
    _keys(hive)
    _config(monkeypatch, configured=True, accepted=False)
    _dispatched(monkeypatch, accepted=())
    calls = _reuse(monkeypatch, {"unit": _Hit()})
    ran = _checkout(monkeypatch)

    assert release.attest_remote(hive["sha"], "mr", GATE_CMD) == 0
    assert sorted(ran) == ["just attest-docs", "just attest-unit"]
    assert all(release_commit is None for _phase, release_commit in calls)


def test_remote_attest_without_the_local_half_runs_nothing(hive, monkeypatch, capsys):
    _keys(hive)
    _config(monkeypatch, configured=True, accepted=True)
    _dispatched(monkeypatch)
    _no_gate(monkeypatch)

    assert release.attest_remote(hive["sha"], "mr", GATE_CMD, local=False) == release.REFUSED
    captured = capsys.readouterr()
    assert "the local half is skipped" in captured.out
    assert "still need local evidence for R" in captured.err and "docs" in captured.err


def test_remote_attest_leaves_the_rest_to_a_running_background_gate(hive, monkeypatch, capsys):
    _keys(hive)
    _config(monkeypatch, configured=True, accepted=True)
    _dispatched(monkeypatch)
    _no_gate(monkeypatch)
    _fire(hive)  # B's background gate of this very tree, alive (this process)

    release.attest_remote(hive["sha"], "mr", GATE_CMD)
    assert "a background gate of this tree is still running" in capsys.readouterr().out


def test_remote_attest_refuses_a_commit_that_is_not_the_tip(hive, monkeypatch, capsys):
    _keys(hive)
    _config(monkeypatch, configured=True, accepted=True)
    monkeypatch.setattr(
        selective_validation, "dispatch_release", lambda *a, **k: pytest.fail("dispatched")
    )
    repo = hive["repo"]
    (repo / "later.txt").write_text("later\n")
    _git("add", "-A", cwd=repo)
    _git("commit", "-qm", "feat: later", cwd=repo)

    assert release.attest_remote(hive["sha"], "mr", GATE_CMD) == release.REFUSED
    assert "is not the tip of main" in capsys.readouterr().err


# ---- just bump's bump-tree gate (RX.5 background, RX.7 second run) ---------------------------


class _Started:
    """A detached child that was never started: the argv is recorded, the pid planted."""

    pid = 999_999

    def terminate(self) -> None:  # pragma: no cover -- only on a marker failure
        pass


def _intercept(monkeypatch, started: list, *, fail: bool = False) -> None:
    """Record every detached start (``start_new_session``); everything else -- git -- runs."""
    real = subprocess.Popen

    def popen(argv, *args, **kwargs):
        if not kwargs.get("start_new_session"):
            return real(argv, *args, **kwargs)
        if fail:
            pytest.fail(f"started {argv!r}")
        started.append(list(argv))
        return _Started()

    monkeypatch.setattr(subprocess, "Popen", popen)


@pytest.fixture
def popen(monkeypatch):
    started: list = []
    _intercept(monkeypatch, started)
    return started


def test_the_bump_tree_gate_in_shadow_fires_only_bs_remote_run(hive, monkeypatch, popen, capsys):
    _keys(hive)
    _config(monkeypatch, configured=True, accepted=False)

    rc = release.bump_tree_gate("mr", GATE_CMD, remote_argv=["python3", "remote.py"])

    assert rc == release.BUMP_GATE_NOT_TAKEN  # today's foreground gate of B still runs
    assert popen == [["python3", "remote.py", hive["sha"], "--no-local", "--hive", "mr"]]
    assert not _marker(hive).exists()  # the remote run writes no marker
    assert "remote evidence only" in capsys.readouterr().out


def test_the_bump_tree_gate_accepted_moves_bs_local_gate_to_the_background(
    hive, monkeypatch, popen
):
    _keys(hive)
    _config(monkeypatch, configured=True, accepted=True)

    rc = release.bump_tree_gate("mr", GATE_CMD, remote_argv=["python3", "remote.py"])

    assert rc == 0
    local, remote = popen
    assert local == [
        sys.executable,
        "-m",
        "beadhive",
        "release",
        "attest",
        hive["sha"],
        "--if-needed",
        "--gate",
        GATE_CMD,
        "--hive",
        "mr",
    ]
    assert remote[:3] == ["python3", "remote.py", hive["sha"]] and "--no-local" in remote
    marker, tree = release._marker_for_tree(hive["entry"], hive["sha"])
    assert marker is not None and marker["pid"] == 999_999 and marker["cmd"] == GATE_CMD
    assert tree == validation_ledger.tree_of(hive["entry"], hive["sha"])


def test_the_bump_tree_gate_falls_back_when_head_is_not_the_tip(hive, monkeypatch, popen):
    _keys(hive)
    _config(monkeypatch, configured=True, accepted=True)
    repo = hive["repo"]
    _git("checkout", "-q", "--detach", "HEAD", cwd=repo)
    (repo / "side.txt").write_text("side\n")
    _git("add", "-A", cwd=repo)
    _git("commit", "-qm", "feat: side", cwd=repo)

    assert release.bump_tree_gate("mr", GATE_CMD, remote_argv=["x"]) == (
        release.BUMP_GATE_NOT_TAKEN
    )
    assert popen == []


def _script(name: str):
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parents[1] / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.reads_repo(
    paths=["scripts/release_bump_gate.py", "scripts/release_attest_remote.py", "justfile"]
)
def test_the_scripts_hand_their_arguments_to_the_release_functions(monkeypatch):
    seen: list = []
    monkeypatch.setattr(release, "bump_tree_gate", lambda *a, **k: seen.append((a, k)) or 4)
    monkeypatch.setattr(release, "attest_remote", lambda *a, **k: seen.append((a, k)) or 1)
    bump = _script("release_bump_gate")
    assert bump.main(["--hive", "mr"]) == 4
    assert seen[-1][0] == ("mr", "")
    assert seen[-1][1]["remote_argv"] == [sys.executable, str(bump.REMOTE)]
    assert bump.REMOTE.name == "release_attest_remote.py" and bump.REMOTE.is_file()
    remote = _script("release_attest_remote")
    assert remote.main(["abc", "--hive", "mr", "--no-local"]) == 1
    assert seen[-1] == (("abc", "mr", ""), {"local": False})
    assert remote.main(["abc", "--run-id", "50691291954"]) == 1  # bh-1ny163
    assert seen[-1] == (("abc", "", ""), {"local": True, "run_id": 50691291954})


@pytest.mark.reads_repo(paths=["justfile"])
def test_the_bump_recipe_falls_back_to_todays_foreground_gate():
    from pathlib import Path

    text = (Path(__file__).resolve().parents[1] / "justfile").read_text(encoding="utf-8")
    body = text.split("\nbump *args:\n", 1)[1].split("\n\n", 1)[0]
    assert body.splitlines()[-1].strip() == (
        "export BH_VALIDATION_RELEASE=1;"
        " uv run --locked python scripts/release_bump_gate.py"
        " || ${BH_EXEC:-bh} release attest --if-needed"
    )
    assert "\nattest-remote" not in text  # every attest-* recipe is an attest key
    assert "\nremote-attest:\n" in text
