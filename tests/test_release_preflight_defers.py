"""The bump preflight may stand on the release push's proof of B instead of R's (bh-er64ua).

Under step 2 of trust ADR Amendment RX (RX.6, ``release_push``) ``just release`` refuses before
any push unless every release key of the bump commit B has a proof, so R's proof at the bump
preflight is a fail-early check only.  The host key ``release.preflight_defers_to_push`` (default
off) lets the preflight pass without it, and only when release-exact is accepted and step 2 is on.

On ``test_release_flow``'s real registered hive with real commits and a real tag.  B's remote run
is a planted read filter (``_Hit``), a detached start is intercepted (``_intercept``), every local
key run is recorded instead of run (``worktree.clean_checkout``) and the step-2 wait reads an
injected clock; nothing is dispatched, pushed or slept on.

| Case | Expected | Tests |
|---|---|---|
| key on, release-exact accepted, release_push on, R has no proofs | ``just bump`` preflight passes
  and says why; B's release-exact run is fired as today | ``test_key_on_*_passes_and_says_why``,
  ``test_the_bump_tree_gate_after_a_deferred_preflight_fires_bs_run_as_today`` |
| same, then B's run red on a key | ``just release`` refuses before any push; ``bh release
  recover`` restores the pre-bump state | ``test_b_red_on_a_key_refuses_*_and_recover_undoes_*`` |
| same, then B fully proven | push proceeds exactly as today | ``test_b_fully_proven_arms_*`` |
| key off (default) | refuses without R's proof, exactly as today | ``test_key_off_*`` |
| key on, release_push off | refuses as today | ``test_key_on_with_release_push_off_*`` |
| key on, release-exact not accepted | refuses as today | ``test_key_on_without_release_exact_*`` |
| a measured red at R (alone or with a missing key) | still refuses |
  ``test_key_on_a_local_red_at_r_*``, ``test_key_on_a_red_and_a_missing_key_*`` |
| every key proven, catalog drift / always-run fails at R | still refuses |
  ``test_key_on_every_key_green_but_*`` |
| a disabled catalog key (no per-key lines) | still refuses | ``test_key_on_a_disabled_*`` |
| keys missing, drift / always-run fails at R | still refuses (the deferral runs both) |
  ``test_key_on_a_missing_key_with_*``, ``test_the_deferral_runs_rs_drift_*`` |
| key placement | host partition; host set works; fleet set refused; HOST layer read only |
  ``test_the_key_*``, ``test_a_fleet_*``, ``test_a_per_hive_*``, ``test_an_unreadable_*`` |
| other preflight checks | origin compare, clean tree, bump-parent receipt (RX.5) unchanged |
  ``test_*_origin_*``, ``test_the_bump_parent_*``, and ``test_a_dirty_tree_*`` in
  test_release_transaction |
"""

from __future__ import annotations

import pytest
from tests.test_release_exact_flow import (
    _checkout,
    _Hit,
    _intercept,
    _keys,
    _record,
    _reuse,
)
from tests.test_release_flow import (
    GATE_CMD,
    _commit_files,
    _git,
    _marker,
    _minted_host_identity,
    _preflight,
    _recover,
    _run,
    _tree_files,
    hive,
)

from beadhive import (
    config,
    config_partition,
    release,
    release_origin,
    selective_validation,
    validation_ledger,
)

_FIXTURES = (hive, _minted_host_identity)

TAG = "v0.1.1"
KEY = "preflight_defers_to_push"


def _step(monkeypatch, *, step2: bool, step1: bool = True) -> None:
    monkeypatch.setattr(selective_validation, "release_exact_configured", lambda *a: step1)
    monkeypatch.setattr(selective_validation, "release_exact_accepted", lambda *a: step1)
    monkeypatch.setattr(selective_validation, "release_push_accepted", lambda *a: step2)


def _host(monkeypatch, load) -> None:
    """Plant the HOST config document's reader (the only layer the key is read from)."""
    monkeypatch.setattr(config, "load_host", load)


def _key(monkeypatch, value) -> None:
    _host(monkeypatch, lambda: {"release": {KEY: value}})


def _r(hive) -> str:
    """R: the integration branch's tip with the 0.1.0 release files, and no proof at all."""
    _keys(hive)
    return _commit_files(hive, _tree_files("0.1.0"), "chore: seed release files")


def _bump(hive) -> str:
    """B: the version-only bump of R, tagged, on main's tip (what ``cz bump`` leaves)."""
    return _commit_files(hive, _tree_files("0.1.1"), "bump: version 0.1.1", tag=TAG)


def _prepare() -> int:
    """``just release``'s step 2 on an injected clock that never advances and never sleeps."""
    return release.release_push_prepare(
        TAG,
        "mr",
        GATE_CMD,
        timeout=0,
        poll=0,
        monotonic=lambda: 0.0,
        sleep=lambda _s: pytest.fail("the step-2 wait slept"),
    )


def _remote_tags(hive) -> str:
    return _git("ls-remote", "--tags", "origin", cwd=hive["repo"])


# ---- key on, release-exact accepted, release_push on, R has no proofs ------------------------


def test_key_on_step_2_on_r_without_proof_passes_and_says_why(hive, monkeypatch):
    r = _r(hive)
    _key(monkeypatch, True)
    _step(monkeypatch, step2=True)
    calls = _reuse(monkeypatch, {})  # no release-exact attestation of R either

    res = _preflight(hive, rev=r)

    assert res.exit_code == 0, res.output
    assert f"R {r[:12]} not proven" in res.output
    assert "release push will prove every release key of B before the push" in res.output
    assert "✗ unit: no local verdict" in res.output and "✗ docs: no local verdict" in res.output
    assert "refusing to bump" not in res.output
    assert calls == [("release", r)]  # R was still read first, exactly as today


def test_the_bump_tree_gate_after_a_deferred_preflight_fires_bs_run_as_today(
    hive, monkeypatch, capsys
):
    r = _r(hive)
    _key(monkeypatch, True)
    _step(monkeypatch, step2=True)
    _reuse(monkeypatch, {})
    assert _preflight(hive, rev=r).exit_code == 0
    bumped = _bump(hive)
    started: list = []
    _intercept(monkeypatch, started)

    assert release.bump_tree_gate("mr", GATE_CMD, remote_argv=["python3", "remote.py"]) == 0

    assert started == [["python3", "remote.py", bumped, "--no-local", "--hive", "mr"]]
    assert not _marker(hive).exists()  # step 2: no local gate of B now, as today
    assert "the proof the release push reads (RX.6)" in capsys.readouterr().out


# ---- same, then B's run: red on a key, or fully proven ---------------------------------------


def _deferred_bump(hive, monkeypatch) -> tuple[str, str]:
    r = _r(hive)
    _key(monkeypatch, True)
    _step(monkeypatch, step2=True)
    _reuse(monkeypatch, {})
    assert _preflight(hive, rev=r).exit_code == 0
    bumped = _bump(hive)
    _intercept(monkeypatch, [])
    assert release.bump_tree_gate("mr", GATE_CMD, remote_argv=["python3", "remote.py"]) == 0
    return r, bumped


def test_b_red_on_a_key_refuses_before_any_push_and_recover_undoes_the_bump(
    hive, monkeypatch, capsys
):
    r, bumped = _deferred_bump(hive, monkeypatch)
    before = _remote_tags(hive)
    _reuse(monkeypatch, {"docs": _Hit()})  # B's run proved docs; unit came back red
    ran = _checkout(monkeypatch, red=("unit",))  # ... and unit's local run is red too

    assert _prepare() == release.RELEASE_PUSH_REFUSED

    err = capsys.readouterr().err
    assert f"B {bumped[:12]} is not proven (without proof: unit)" in err
    assert "NOTHING WAS PUSHED" in err and "release recover" in err
    assert ran == ["just attest-unit"]
    path = release._release_push_record(hive["repo"])
    assert path is not None and not path.exists()  # the push hook is not armed
    assert _remote_tags(hive) == before and TAG not in before  # nothing left the machine

    res = _recover(hive, bumped, "--apply")

    assert res.exit_code == 0, res.output
    assert _git("rev-parse", "HEAD", cwd=hive["repo"]) == r  # the pre-bump state
    assert _git("tag", "--list", TAG, cwd=hive["repo"]) == ""


def test_b_fully_proven_arms_the_push_exactly_as_today(hive, monkeypatch, capsys):
    _r_sha, bumped = _deferred_bump(hive, monkeypatch)
    _reuse(monkeypatch, {"unit": _Hit(), "docs": _Hit()})
    ran = _checkout(monkeypatch)

    assert _prepare() == 0

    out = capsys.readouterr().out
    assert ran == []  # every key from B's own release-exact run
    assert f"release push armed for B {bumped[:12]} with {TAG}" in out
    assert release.release_push_hook(bumped, TAG, "mr", GATE_CMD) == 0


# ---- refuses as today: key off, release_push off, release-exact not accepted, a red at R -----


def _today(hive, monkeypatch, r: str, *, step2: bool, step1: bool = True) -> str:
    """The preflight's refusal with the key absent: today's output, for byte comparison."""
    _host(monkeypatch, dict)
    _step(monkeypatch, step2=step2, step1=step1)
    res = _preflight(hive, rev=r)
    assert res.exit_code == 1
    return res.output


@pytest.mark.parametrize("value", [False, "true", 1], ids=["false", "string", "int"])
def test_key_off_refuses_without_rs_proof_exactly_as_today(hive, monkeypatch, value):
    r = _r(hive)
    _reuse(monkeypatch, {})
    today = _today(hive, monkeypatch, r, step2=True)
    _key(monkeypatch, value)  # only the boolean True turns it on

    res = _preflight(hive, rev=r)

    assert res.exit_code == 1
    assert res.output == today
    assert "THE BUMP IS REFUSED" in res.output and "refusing to bump" in res.output


def test_key_on_with_release_push_off_refuses_as_today(hive, monkeypatch):
    r = _r(hive)
    _reuse(monkeypatch, {})
    today = _today(hive, monkeypatch, r, step2=False)
    _key(monkeypatch, True)

    res = _preflight(hive, rev=r)

    assert res.exit_code == 1
    assert "refusing to bump" in res.output and "not proven" not in res.output
    assert "release_push, RX.6) is off for this hive: R's proof is still required" in res.output
    assert res.output.replace(_note(res.output), "") == today


def _note(output: str) -> str:
    return next(line + "\n" for line in output.splitlines() if "is on, but" in line)


def test_key_on_without_release_exact_accepted_refuses_as_today(hive, monkeypatch):
    r = _r(hive)
    _reuse(monkeypatch, {})
    today = _today(hive, monkeypatch, r, step2=True, step1=False)
    _key(monkeypatch, True)

    res = _preflight(hive, rev=r)

    assert res.exit_code == 1
    assert res.output == today and "release-exact" not in res.output


def test_key_on_off_the_tip_refuses_as_today(hive, monkeypatch):
    """R must be the integration branch's tip: an older commit reads the local ledger only."""
    r = _r(hive)
    _commit_files(hive, {"later.txt": "later\n"}, "feat: later")  # main moved past R
    _reuse(monkeypatch, {})
    today = _today(hive, monkeypatch, r, step2=True)
    _key(monkeypatch, True)

    res = _preflight(hive, rev=r)

    assert res.exit_code == 1 and res.output == today
    assert "is not the tip of main" in res.output


def test_key_on_a_local_red_at_r_still_refuses(hive, monkeypatch):
    r = _r(hive)
    _record(hive, "unit", rc=1, rev=r)  # a measured red, not a missing proof
    _key(monkeypatch, True)
    _step(monkeypatch, step2=True)
    _reuse(monkeypatch, {})

    res = _preflight(hive, rev=r)

    assert res.exit_code == 1
    assert "R has a local verdict that is not green for unit" in res.output
    assert "refusing to bump" in res.output and "not proven:" not in res.output


def _drift(monkeypatch, reason: str | None = "planted drift") -> list:
    """The catalog drift check, planted: ``reason`` (``None``: no drift); calls recorded."""
    calls: list = []

    def fake(entry, cfg, rev, checkout=None):
        calls.append(rev)
        return reason

    monkeypatch.setattr(selective_validation, "catalog_drift", fake)
    return calls


def _always_run(monkeypatch, ok: bool) -> list:
    """The always-run set, planted: nothing is spawned; calls recorded."""
    calls: list = []

    def fake(entry, cfg):
        calls.append(entry["prefix"])
        return ok

    monkeypatch.setattr(validation_ledger, "always_run_ok", fake)
    return calls


def _deferred_refusal(hive, monkeypatch, r: str) -> str:
    _key(monkeypatch, True)
    _step(monkeypatch, step2=True)
    _reuse(monkeypatch, {})
    res = _preflight(hive, rev=r)
    assert res.exit_code == 1, res.output
    assert "refusing to bump" in res.output and "not proven:" not in res.output
    return res.output


def test_key_on_every_key_green_but_catalog_drift_at_r_still_refuses(hive, monkeypatch):
    """(a) Nothing is missing: the drift check is what refused, and B's proof is no stand-in."""
    r = _r(hive)
    _record(hive, "unit", rev=r)
    _record(hive, "docs", rev=r)
    _drift(monkeypatch)

    out = _deferred_refusal(hive, monkeypatch, r)

    assert "every key has a source, but the catalog drift or always-run check failed" in out
    assert "every release key of R has a proof and the catalog drift or always-run" in out


def test_key_on_every_key_green_but_always_run_failing_at_r_still_refuses(hive, monkeypatch):
    r = _r(hive)
    _record(hive, "unit", rev=r)
    _record(hive, "docs", rev=r)
    _drift(monkeypatch, None)
    ran = _always_run(monkeypatch, ok=False)

    out = _deferred_refusal(hive, monkeypatch, r)

    assert ran == ["mr"]  # once, by R's read: the deferral never reached its own checks
    assert "every release key of R has a proof and the catalog drift or always-run" in out


def test_key_on_a_disabled_catalog_key_still_refuses(hive, monkeypatch):
    """(b) A disabled key: the read refuses before any key, so there are no per-key lines and
    nothing missing for B's proof to stand in for (B would refuse the same way, only later)."""
    r = _r(hive)
    hive["entry"]["work"]["attest"]["keys"][1].update(enabled=False, disabled_reason="planted")

    out = _deferred_refusal(hive, monkeypatch, r)

    assert "R's release read gave no result per release key" in out
    assert "disabled key" in out


def test_key_on_a_missing_key_with_catalog_drift_at_r_still_refuses(hive, monkeypatch):
    """The deferral path runs R's drift check itself: R's read never reaches it with a key
    missing, and B's proof does not cover a drifted catalog."""
    r = _r(hive)
    calls = _drift(monkeypatch)
    ran = _always_run(monkeypatch, ok=True)

    out = _deferred_refusal(hive, monkeypatch, r)

    assert len(calls) == 1 and ran == []  # drift first; always-run never ran after it
    assert "the catalog drift check fails at R" in out


def test_key_on_a_missing_key_with_always_run_failing_at_r_still_refuses(hive, monkeypatch):
    r = _r(hive)
    _drift(monkeypatch, None)
    ran = _always_run(monkeypatch, ok=False)

    out = _deferred_refusal(hive, monkeypatch, r)

    assert ran == ["mr"]
    assert "the always-run check fails at R" in out


def test_the_deferral_runs_rs_drift_and_always_run_checks_once_each(hive, monkeypatch):
    r = _r(hive)
    _record(hive, "docs", rev=r)  # docs green locally; unit has no proof at all
    drift = _drift(monkeypatch, None)
    ran = _always_run(monkeypatch, ok=True)
    _key(monkeypatch, True)
    _step(monkeypatch, step2=True)
    _reuse(monkeypatch, {})

    res = _preflight(hive, rev=r)

    assert res.exit_code == 0, res.output
    assert f"R {r[:12]} not proven" in res.output
    assert "✓ docs: local current verdict" in res.output
    assert "✗ unit: no local verdict" in res.output
    assert drift == [_git("rev-parse", f"{r}^{{tree}}", cwd=hive["repo"])] and ran == ["mr"]


def test_key_on_a_red_and_a_missing_key_at_r_still_refuses(hive, monkeypatch):
    r = _r(hive)
    _record(hive, "unit", rc=1, rev=r)  # docs has no proof; unit is a measured red

    out = _deferred_refusal(hive, monkeypatch, r)

    assert "R has a local verdict that is not green for unit:" in out


# ---- other preflight checks stay as they are -------------------------------------------------


def test_key_on_a_refusing_origin_compare_still_refuses_before_any_release_read(hive, monkeypatch):
    r = _r(hive)
    _key(monkeypatch, True)
    _step(monkeypatch, step2=True)
    refused = release_origin.OriginVerdict(release_origin.REFUSE, True, "✗ origin/main is ahead")
    monkeypatch.setattr(release, "origin_verdict", lambda *a, **k: refused)
    monkeypatch.setattr(
        release, "_check_release", lambda *a, **k: pytest.fail("read past the origin compare")
    )

    res = _preflight(hive, rev=r)

    assert res.exit_code == release.REFUSED
    assert "origin/main is ahead" in res.output


def test_the_bump_parent_relaxation_holds_with_no_r_proof_at_all(hive, monkeypatch):
    """RX.5: step 2's remote run could not start, so B's gate is step 1's keys-path ``attest
    --if-needed``.  With nothing proven at R (no local verdict, no release-exact attestation),
    the bump-parent check still relaxes on the config alone and every key runs on B."""
    _r(hive)
    _key(monkeypatch, True)
    _step(monkeypatch, step2=True)
    calls = _reuse(monkeypatch, {})
    _bump(hive)
    ran = _checkout(monkeypatch)

    res = _run(hive, "attest", "--if-needed", "--gate", GATE_CMD)

    assert res.exit_code == 0, res.output
    assert "release-exact is accepted for this hive" in res.output
    assert "refusing carry-forward" not in res.output
    assert sorted(ran) == ["just attest-docs", "just attest-unit"]
    assert all(release_commit is None for _phase, release_commit in calls)


def test_the_bump_parent_check_still_refuses_when_release_exact_is_not_accepted(hive, monkeypatch):
    _r(hive)
    _key(monkeypatch, True)
    _step(monkeypatch, step2=False, step1=False)
    _bump(hive)
    _checkout(monkeypatch)

    res = _run(hive, "attest", "--if-needed", "--gate", GATE_CMD)

    assert res.exit_code == 1
    assert "release metadata bump parent has no green release profile" in res.output


# ---- key placement ---------------------------------------------------------------------------


def test_the_key_is_host_partitioned_and_the_rest_of_release_stays_fleet():
    assert config_partition.partition_of(f"release.{KEY}") == config_partition.HOST
    assert f"release.{KEY}" in config_partition.HOST_KEYS
    assert config_partition.partition_of("release.strategy") == config_partition.FLEET
    assert config_partition.partition_of("release.channel_stale_days") == config_partition.FLEET


FLEET_YAML = """\
schema_version: 1
delimiter: ':'
providers: [github]
managed_repos: []
exclude:
  orgs: []
  repos: []
work:
  validate_cmd: just check
"""


@pytest.fixture
def bh_home(tmp_path, monkeypatch):
    home = tmp_path / "bh-home"
    (home / "hq").mkdir(parents=True)
    monkeypatch.setenv("BH_HOME", str(home))
    for var in ("BH_CONFIG", "WS_CONFIG", "BH_HQ", "WS_HQ"):
        monkeypatch.delenv(var, raising=False)
    (home / "hq" / "fleet.yaml").write_text(FLEET_YAML)
    (home / "config.yaml").write_text("otel:\n  enabled: false\n")
    return home


def test_the_key_defaults_off():
    assert config.release_preflight_defers_to_push({}) is False
    assert config.release_preflight_defers_to_push({"release": {}}) is False


def test_the_key_is_set_with_scope_host(bh_home):
    res = config.set_value(f"release.{KEY}", "true", scope=config.SCOPE_HOST)

    assert res["ok"] is True, res
    assert f"{KEY}: true" in (bh_home / "config.yaml").read_text()
    assert KEY not in (bh_home / "hq" / "fleet.yaml").read_text()
    assert config.release_preflight_defers_to_push() is True  # the HOST document, read now


def test_a_fleet_scope_set_of_the_key_is_refused(bh_home):
    res = config.set_value(f"release.{KEY}", "true", scope=config.SCOPE_FLEET)

    assert res["ok"] is False
    assert "host-owned" in res["problems"][0]["message"]
    assert KEY not in (bh_home / "hq" / "fleet.yaml").read_text()


def test_a_per_hive_release_override_does_not_set_the_key():
    """The per-hive ``release`` override lives in the fleet document: never read for this key."""
    host = {"managed_repos": [{"prefix": "mr", "release": {KEY: True}}]}
    assert config.release_preflight_defers_to_push(host) is False


def test_a_fleet_yaml_value_of_the_key_is_ignored(bh_home):
    """Only the HOST layer is read: a value hand-written into fleet.yaml never opts a frame in,
    even where the merged ``config.load()`` view would carry it."""
    (bh_home / "hq" / "fleet.yaml").write_text(FLEET_YAML + f"release:\n  {KEY}: true\n")

    assert config.load()["release"][KEY] is True  # the merged view carries it ...
    assert config.release_preflight_defers_to_push() is False  # ... the HOST read does not


def test_an_unreadable_host_document_reads_the_key_off(monkeypatch):
    def broken():
        raise config.ConfigError("planted: host configuration YAML syntax invalid")

    _host(monkeypatch, broken)

    assert config.release_preflight_defers_to_push() is False


def test_a_fleet_layer_value_does_not_defer_the_preflight(hive, monkeypatch):
    """The merged view (``config.load()``) carries the key on, the HOST document does not: the
    preflight refuses exactly as today."""
    r = _r(hive)
    _reuse(monkeypatch, {})
    today = _today(hive, monkeypatch, r, step2=True)
    hive["cfg"]["release"] = {KEY: True}  # what a fleet.yaml value would put in the merged view

    res = _preflight(hive, rev=r)

    assert res.exit_code == 1 and res.output == today


# ---- the release lane's host keys (bh-7yqvzp) -------------------------------------------------


@pytest.mark.parametrize("lane_key", ["lane", "lane_max_hold_seconds"])
def test_the_release_lane_keys_are_host_partitioned(lane_key):
    assert config_partition.partition_of(f"release.{lane_key}") == config_partition.HOST
    assert f"release.{lane_key}" in config_partition.HOST_KEYS


def test_the_release_lane_is_on_by_default_and_turned_off_with_scope_host(bh_home):
    assert config.release_lane_enabled() is True
    res = config.set_value("release.lane", "false", scope=config.SCOPE_HOST)

    assert res["ok"] is True, res
    assert "lane: false" in (bh_home / "config.yaml").read_text()
    assert config.release_lane_enabled() is False  # off: today's behaviour, no lane


@pytest.mark.parametrize(
    ("lane_key", "value"), [("lane", "false"), ("lane_max_hold_seconds", "60")]
)
def test_a_fleet_scope_set_of_a_release_lane_key_is_refused(bh_home, lane_key, value):
    res = config.set_value(f"release.{lane_key}", value, scope=config.SCOPE_FLEET)

    assert res["ok"] is False
    assert "host-owned" in res["problems"][0]["message"]
    assert lane_key not in (bh_home / "hq" / "fleet.yaml").read_text()


def test_a_fleet_yaml_value_does_not_turn_the_release_lane_off(bh_home):
    (bh_home / "hq" / "fleet.yaml").write_text(FLEET_YAML + "release:\n  lane: false\n")

    assert config.load()["release"]["lane"] is False  # the merged view carries it ...
    assert config.release_lane_enabled() is True  # ... the HOST read does not


def test_an_unreadable_host_document_keeps_the_release_lane_on(monkeypatch):
    def broken():
        raise config.ConfigError("planted: host configuration YAML syntax invalid")

    _host(monkeypatch, broken)

    assert config.release_lane_enabled() is True
    assert config.release_lane_max_hold_seconds() == 14400
