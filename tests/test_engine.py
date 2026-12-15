"""The Engine seam (bh-dw3e.5) — `beads:` config + the `bd` adapter.

`BdEngine` is a pure extraction: every method must build the EXACT `bd` command its call site
used to build inline. These tests patch `bd._run` (the same seam `bd.run`/`bd.json` tests use)
so no real `bd` binary is needed, and assert on the recorded command/kwargs.
"""

from __future__ import annotations

import json
import os
import subprocess
from collections import namedtuple

import pytest

from beadhive import bd, config, engine, host_fence, store_locator

Completed = namedtuple("Completed", "returncode stdout stderr")


def _sans_env(kwargs):
    """Recorded kwargs with the ``BD_DOLT_AUTO_PUSH=false`` every bd call now carries (bh-0j84u0;
    asserted in its own tests below) removed: an inherited-environment copy is dropped, an
    explicit caller env is kept minus that key, so the shape checks stay about the shape."""
    kwargs = dict(kwargs)
    env = dict(kwargs.pop("env", None) or {})
    if env:
        assert env.pop("BD_DOLT_AUTO_PUSH") == "false"
        inherited = {k: v for k, v in os.environ.items() if k != "BD_DOLT_AUTO_PUSH"}
        if env != inherited:
            kwargs["env"] = env
    return kwargs


# ---- config: beads: section -------------------------------------------------


def test_beads_in_known_sections():
    assert "beads" in config.KNOWN_SECTIONS


def test_beads_cfg_defaults_to_empty():
    assert config.beads_cfg({}) == {}
    assert config.beads_cfg({"beads": None}) == {}


def test_beads_engine_defaults_to_bd():
    assert config.beads_engine({}) == "bd"
    assert config.beads_engine({"beads": {"engine": "bd"}}) == "bd"


def test_beads_engine_reads_configured_value():
    assert config.beads_engine({"beads": {"engine": "br"}}) == "br"


# ---- get_engine() ------------------------------------------------------------


def test_get_engine_defaults_to_bd_engine():
    got = engine.get_engine({})
    assert isinstance(got, engine.BdEngine)
    assert got.name == "bd"


def test_get_engine_falls_back_to_bd_when_config_missing(monkeypatch):
    def raise_not_found():
        raise FileNotFoundError("no config yet")

    monkeypatch.setattr(config, "load", raise_not_found)
    assert isinstance(engine.get_engine(), engine.BdEngine)


def test_get_engine_rejects_unimplemented_engine():
    with pytest.raises(ValueError, match="br"):
        engine.get_engine({"beads": {"engine": "br"}})


# ---- BdEngine: each method is a pure extraction of its call site's original body -----------


def test_passthrough_matches_bd_run_shape(monkeypatch):
    calls = []
    monkeypatch.setattr(bd, "_run", lambda cmd, **k: calls.append((cmd, k)) or Completed(0, "", ""))

    engine.BdEngine().passthrough(["show", "mr-1"], "/hive", actor="dev/a", capture=True)

    cmd, kwargs = calls[0]
    assert cmd == ["bd", "-C", "/hive", "--actor", "dev/a", "show", "mr-1"]
    assert _sans_env(kwargs) == {"check": False, "capture": True, "timeout": engine.STATE_TIMEOUT}


def test_passthrough_omits_actor_flag_when_unset(monkeypatch):
    calls = []
    monkeypatch.setattr(bd, "_run", lambda cmd, **k: calls.append(cmd) or Completed(0, "", ""))

    engine.BdEngine().passthrough(["list"], "/hive")

    assert calls[0] == ["bd", "-C", "/hive", "list"]


def test_export_jsonl_matches_hub_sync_shape(monkeypatch):
    calls = []
    monkeypatch.setattr(bd, "_run", lambda cmd, **k: calls.append((cmd, k)) or Completed(0, "", ""))

    engine.BdEngine().export_jsonl("/hive", "/hive/.beads/issues.jsonl", env={"X": "1"})

    cmd, kwargs = calls[0]
    assert cmd == ["bd", "-C", "/hive", "export", "-o", "/hive/.beads/issues.jsonl"]
    assert _sans_env(kwargs) == {
        "env": {"X": "1"},
        "check": False,
        "capture": True,
        "timeout": engine.STATE_TIMEOUT,
    }


def test_stream_gate_list_reads_all_states_without_default_limit(monkeypatch):
    calls = []
    monkeypatch.setattr(bd, "_run", lambda cmd, **k: calls.append((cmd, k)) or Completed(0, "", ""))

    engine.BdEngine().list_gates("/hive")

    cmd, kwargs = calls[0]
    assert cmd == [
        "bd",
        "-C",
        "/hive",
        "gate",
        "list",
        "--limit",
        "0",
        "--all",
        "--json",
    ]
    assert _sans_env(kwargs) == {"check": False, "capture": True, "timeout": engine.STATE_TIMEOUT}


def test_import_jsonl_matches_import_labeled_shape(monkeypatch):
    calls = []
    monkeypatch.setattr(bd, "_run", lambda cmd, **k: calls.append((cmd, k)) or Completed(0, "", ""))

    engine.BdEngine().import_jsonl("/hive", ["--dry-run", "/tmp/x.jsonl"])

    cmd, kwargs = calls[0]
    assert cmd == ["bd", "import", "--dry-run", "/tmp/x.jsonl"]
    assert _sans_env(kwargs) == {
        "check": False,
        "capture": True,
        "cwd": "/hive",
        "timeout": engine.STATE_TIMEOUT,
    }


def test_import_jsonl_passes_none_cwd_through_unstringified(tmp_path, monkeypatch):
    """bh-r7mq.1 regression: the default (no `-a`/`-r`) `bh bd import` route hands `cwd=None`
    down to `import_jsonl` (route.targets' "cwd" mode). `str(None)` used to become the literal
    directory "None", so subprocess tried (and failed) to chdir into it — every readable-source
    import crashed. `cwd=None` must reach `_run`'s `cwd=` kwarg as real `None` (subprocess's
    "inherit the parent's cwd" sentinel), matching the un-extracted `bd._run_one` reference."""
    calls = []
    monkeypatch.setattr(bd, "_run", lambda cmd, **k: calls.append((cmd, k)) or Completed(0, "", ""))
    monkeypatch.chdir(tmp_path)  # cwd=None means the process cwd: a temp tree (bh-7ztjdv)

    engine.BdEngine().import_jsonl(None, ["/tmp/x.jsonl"])

    cmd, kwargs = calls[0]
    assert cmd == ["bd", "import", "/tmp/x.jsonl"]
    assert kwargs["cwd"] is None  # not the string "None"


def test_bootstrap_matches_hub_fetch_cache_shape(monkeypatch):
    calls = []
    monkeypatch.setattr(bd, "_run", lambda cmd, **k: calls.append((cmd, k)) or Completed(0, "", ""))

    engine.BdEngine().bootstrap("/cache", env={"BD_NON_INTERACTIVE": "1"})

    cmd, kwargs = calls[0]
    assert cmd == ["bd", "bootstrap", "--non-interactive"]
    assert _sans_env(kwargs) == {
        "cwd": "/cache",
        "env": {"BD_NON_INTERACTIVE": "1"},
        "check": False,
        "capture": False,
        "timeout": engine.STATE_TIMEOUT,
    }


def test_bootstrap_plan_is_the_read_only_dry_run_of_the_same_store(monkeypatch):
    """bh-oj5bw: the plan probe asks bd what `bootstrap` would do for the SAME store (same
    process-cwd shape), read-only, bounded by the caller's timeout."""
    calls = []
    monkeypatch.setattr(bd, "_run", lambda cmd, **k: calls.append((cmd, k)) or Completed(0, "", ""))

    engine.BdEngine().bootstrap_plan("/hive", env={"BEADS_DOLT_AUTO_START": "0"}, timeout=180)

    cmd, kwargs = calls[0]
    assert cmd == ["bd", "bootstrap", "--dry-run", "--json"]
    assert _sans_env(kwargs) == {
        "cwd": "/hive",
        "env": {"BEADS_DOLT_AUTO_START": "0"},
        "check": False,
        "capture": True,
        "timeout": 180,
    }


def test_push_state_commits_then_pushes_matching_report_shape(monkeypatch):
    calls = []
    monkeypatch.setattr(bd, "_run", lambda cmd, **k: calls.append((cmd, k)) or Completed(0, "", ""))

    result = engine.BdEngine().push_state("/hive", actor="dev/a", message="report: title")

    assert [c for c, _ in calls] == [
        ["bd", "-C", "/hive", "--actor", "dev/a", "dolt", "commit", "-m", "report: title"],
        ["bd", "-C", "/hive", "--actor", "dev/a", "dolt", "push"],
    ]
    assert result.returncode == 0  # the push result, per report.py's original contract


def test_push_state_without_commit_only_pushes_and_commit_state_only_commits(monkeypatch):
    """`work.state_push: background` (bh-ez4hp4) commits inline and pushes in a child."""
    calls = []
    monkeypatch.setattr(bd, "_run", lambda cmd, **k: calls.append(cmd) or Completed(0, "", ""))
    eng = engine.BdEngine()

    eng.commit_state("/hive", actor="dev/a", message="assign mr-1 -> dev/b")
    eng.push_state("/hive", actor="dev/a", message="assign mr-1 -> dev/b", commit=False)

    assert calls == [
        ["bd", "-C", "/hive", "--actor", "dev/a", "dolt", "commit", "-m", "assign mr-1 -> dev/b"],
        ["bd", "-C", "/hive", "--actor", "dev/a", "dolt", "push"],
    ]


def test_push_state_returns_push_failure_even_if_commit_is_a_noop(monkeypatch):
    """Matches report.py's original: commit's result is never checked (an empty commit isn't a
    failure); only push's exit code is."""

    def fake_run(cmd, **k):
        if cmd[-2:] == ["dolt", "push"]:
            return Completed(1, "", "Error: push failed")
        return Completed(1, "", "Error: commit: dolt commit: nothing to commit")

    monkeypatch.setattr(bd, "_run", fake_run)

    result = engine.BdEngine().push_state("/hive", message="report: title")

    assert result.returncode == 1
    assert "push failed" in result.stderr


def test_push_state_reserves_immediately_before_bd_and_verifies_after(monkeypatch):
    events = []
    reservation = host_fence.PushReservation(
        prefix="tt",
        held="abc",
        fence=host_fence.EpochFence(epoch=7, host_id="host", seq=2),
    )

    def fake_run(cmd, **_kw):
        events.append("push" if cmd[-2:] == ["dolt", "push"] else "commit")
        return Completed(0, "", "")

    monkeypatch.setattr(bd, "_run", fake_run)
    monkeypatch.setattr(
        host_fence,
        "reserve_managed_push",
        lambda remote, **_kw: events.append(f"reserve:{remote}") or reservation,
    )
    monkeypatch.setattr(
        host_fence,
        "verify_managed_push",
        lambda remote, **_kw: events.append(f"verify:{remote}"),
    )

    result = engine.BdEngine().push_state("/hive", message="m")

    assert result.returncode == 0
    assert events == ["commit", "reserve:origin", "push", "verify:origin"]


def test_push_state_fence_rejection_never_invokes_bd_push(monkeypatch):
    calls = []
    monkeypatch.setattr(bd, "_run", lambda cmd, **_kw: calls.append(cmd) or Completed(0, "", ""))
    monkeypatch.setattr(
        host_fence,
        "reserve_managed_push",
        lambda *_a, **_kw: (_ for _ in ()).throw(host_fence.FenceRejected("stale")),
    )

    result = engine.BdEngine().push_state("/hive", message="m")

    assert result.returncode == 1
    assert "preflight refused" in result.stderr
    assert all(cmd[-2:] != ["dolt", "push"] for cmd in calls)


def test_push_state_postflight_reports_that_data_may_have_landed(monkeypatch):
    reservation = host_fence.PushReservation(
        prefix="tt",
        held="abc",
        fence=host_fence.EpochFence(epoch=7, host_id="host", seq=2),
    )
    monkeypatch.setattr(bd, "_run", lambda *_a, **_kw: Completed(0, "ok", ""))
    monkeypatch.setattr(host_fence, "reserve_managed_push", lambda *_a, **_kw: reservation)
    monkeypatch.setattr(
        host_fence,
        "verify_managed_push",
        lambda *_a, **_kw: (_ for _ in ()).throw(host_fence.FenceViolation("DATA MAY HAVE LANDED")),
    )

    result = engine.BdEngine().push_state("/hive", message="m")

    assert result.returncode == 1
    assert "DATA MAY HAVE LANDED" in result.stderr


def test_pull_state_runs_dolt_pull(monkeypatch):
    calls = []
    monkeypatch.setattr(bd, "_run", lambda cmd, **k: calls.append(cmd) or Completed(0, "", ""))

    engine.BdEngine().pull_state("/hive")

    assert calls[0] == ["bd", "-C", "/hive", "dolt", "pull"]


# ---- backup / backup_restore — connection-oriented (bh-areg.1) ----------------


def test_backup_runs_add_then_sync(monkeypatch):
    calls = []
    monkeypatch.setattr(bd, "_run", lambda cmd, **k: calls.append((cmd, k)) or Completed(0, "", ""))

    result = engine.BdEngine().backup("/hive", "/backups/hq/2026-08-01T000000Z/dolt-native")

    assert [c for c, _ in calls] == [
        ["bd", "-C", "/hive", "backup", "add", "/backups/hq/2026-08-01T000000Z/dolt-native"],
        ["bd", "-C", "/hive", "backup", "sync"],
    ]
    assert result.returncode == 0


def test_backup_stops_after_a_failed_add_and_never_runs_sync(monkeypatch):
    monkeypatch.setattr(
        bd, "_run", lambda cmd, **k: Completed(1, "", "Error: no beads database found")
    )

    result = engine.BdEngine().backup("/hive", "/backups/x")

    assert result.returncode == 1
    assert "no beads database found" in result.stderr


def test_backup_restore_matches_bd_cli_shape(monkeypatch):
    calls = []
    monkeypatch.setattr(bd, "_run", lambda cmd, **k: calls.append((cmd, k)) or Completed(0, "", ""))

    engine.BdEngine().backup_restore(
        "/hive", "/backups/hq/2026-08-01T000000Z/dolt-native", actor="dev/a"
    )

    cmd, _ = calls[0]
    assert cmd == [
        "bd",
        "-C",
        "/hive",
        "--actor",
        "dev/a",
        "backup",
        "restore",
        "/backups/hq/2026-08-01T000000Z/dolt-native",
        "--force",
    ]


# ---- state verbs are time-bounded (bh-uxew) ----------------------------------------------
# A hung `bd dolt pull` is NOT a failure — it never returns, so `work._pull_state`'s
# returncode check never runs and `bh work claim`/`resume` wedge for the whole hive. These
# pin the bound and the failure SHAPE the existing warn-and-continue path depends on.


@pytest.mark.parametrize(
    "verb, call",
    [
        ("pull", lambda e: e.pull_state("/hive")),
        ("push", lambda e: e.push_state("/hive", message="m")),
    ],
)
def test_state_verbs_pass_a_timeout(verb, call, monkeypatch):
    kwargs = []
    monkeypatch.setattr(bd, "_run", lambda cmd, **k: kwargs.append(k) or Completed(0, "", ""))

    call(engine.BdEngine())

    assert kwargs, f"dolt {verb} made no subprocess call"
    expected = {engine.STATE_TIMEOUT}
    if verb == "push":
        push_timeout = engine._fsck_timeout("/hive") + 60.0
        expected.add(push_timeout)
        push = next(k for k in kwargs if k.get("timeout") == push_timeout)
        assert push["env"]["BEADS_FSCK_TIMEOUT"] == str(engine.FSCK_TIMEOUT)
    assert {k.get("timeout") for k in kwargs} == expected


def test_push_fsck_timeout_reports_an_exact_safe_retry(monkeypatch):
    def run(cmd, **kwargs):
        if cmd[-2:] == ["dolt", "push"]:
            return Completed(1, "", "pre-push fsck timed out")
        return Completed(0, "", "")

    monkeypatch.setattr(bd, "_run", run)
    res = engine.BdEngine().push_state("/hive", message="m")

    assert res.returncode == 1
    assert "BEADS_FSCK_TIMEOUT=600 bh hive sync --push" in res.stderr
    assert "does not indicate corruption" in res.stderr
    assert "CALL DOLT_GC()" in res.stderr
    assert "offline `dolt gc`" in res.stderr


def test_fsck_timeout_scales_with_store_size(monkeypatch):
    monkeypatch.setattr(engine, "_state_store_bytes", lambda _cwd: 3 * 1024**3)
    assert engine._fsck_timeout("/hive") == engine.FSCK_TIMEOUT + 180


def test_state_store_size_uses_mode_aware_dolt_database(tmp_path, monkeypatch):
    database = tmp_path / "shared-server" / "dolt" / "hive_db"
    database.mkdir(parents=True)
    (database / "chunk").write_bytes(b"x" * 17)
    monkeypatch.setattr(store_locator, "database_dir", lambda _cwd: database)

    assert engine._state_store_bytes(tmp_path / "hive") == 17


def test_pull_state_converts_a_hang_into_a_nonzero_result(monkeypatch):
    """The load-bearing conversion: TimeoutExpired becomes a non-zero CompletedProcess, so
    callers' existing returncode checks handle a wedged remote unchanged instead of the
    exception escaping (or the call never returning at all)."""

    def hang(cmd, **k):
        raise subprocess.TimeoutExpired(cmd, k.get("timeout"))

    monkeypatch.setattr(bd, "_run", hang)

    res = engine.BdEngine().pull_state("/hive")

    assert res.returncode == 124  # conventional timeout exit code
    assert "timed out" in res.stderr


def test_a_timed_out_pull_reads_as_a_real_failure_not_no_remote(monkeypatch):
    """`work._pull_state` skips silently on 'no remote' and warns on anything else. A timeout
    must land on the WARN side — a wedged remote is a real problem the operator should see,
    not a single-host no-op."""

    def hang(cmd, **k):
        raise subprocess.TimeoutExpired(cmd, k.get("timeout"))

    monkeypatch.setattr(bd, "_run", hang)

    res = engine.BdEngine().pull_state("/hive")
    line = bd.err_line(res)

    assert "no remote" not in line.lower()
    assert "timed out" in line


def test_state_channel_is_the_dolt_data_ref():
    assert engine.BdEngine().state_channel("/hive") == "refs/dolt/data"


# ---- BdEngine.federation_status — parses `bd federation status --json` defensively --------
# JSON shapes below verified against a live bd (2026-07): a real file:// peer, an unreachable
# peer, and the no-peer project.


def _status_json(peers, pending=0):
    return json.dumps({"peers": peers, "pendingChanges": pending, "schema_version": 1})


REACHABLE_PEER = {
    "ReachError": "",
    "Reachable": True,
    "Status": {
        "HasConflicts": False,
        "LastSync": "0001-01-01T00:00:00Z",
        "LocalAhead": 2,
        "LocalBehind": 1,
        "Peer": "hub",
    },
    "URL": "file:///towns/hub",
}

UNREACHABLE_PEER = {
    "ReachError": "fetch from ghost: no such host",
    "Reachable": False,
    "Status": {
        "HasConflicts": False,
        "LastSync": "0001-01-01T00:00:00Z",
        "LocalAhead": -1,
        "LocalBehind": -1,
        "Peer": "ghost",
    },
    "URL": "https://nonexistent.invalid:3306/beads",
}


def test_federation_status_builds_command_and_parses_verified_shape(monkeypatch):
    calls = []
    payload = _status_json([REACHABLE_PEER], 3)
    monkeypatch.setattr(
        bd, "_run", lambda cmd, **k: calls.append((cmd, k)) or Completed(0, payload, "")
    )

    got = engine.BdEngine().federation_status("/hive")

    cmd, kwargs = calls[0]
    assert cmd == ["bd", "-C", "/hive", "federation", "status", "--json"]
    assert _sans_env(kwargs) == {
        "check": False,
        "capture": True,
        "timeout": engine.FEDERATION_TIMEOUT,
    }
    assert got == engine.FederationStatus(
        ok=True,
        pending_changes=3,
        peers=(
            engine.FederationPeer(
                peer="hub",
                url="file:///towns/hub",
                reachable=True,
                ahead=2,
                behind=1,
                remote_observed_at="0001-01-01T00:00:00Z",
            ),
        ),
    )


def test_federation_status_timeout_is_not_ok(monkeypatch):
    def raise_timeout(cmd, **k):
        raise subprocess.TimeoutExpired(cmd, k.get("timeout"))

    monkeypatch.setattr(bd, "_run", raise_timeout)

    got = engine.BdEngine().federation_status("/hive", timeout=0.1)

    assert got == engine.FederationStatus(ok=False, error="timeout")


def test_federation_status_unreachable_peer_keeps_reach_error_and_unknown_counts(monkeypatch):
    """An unreachable peer must never read as in-sync: reachable stays False, ReachError is
    surfaced, and bd's -1/unknown counts are preserved (not coerced to 0/0). A peer entry
    with no Status at all parses to safe defaults instead of crashing."""
    payload = _status_json([UNREACHABLE_PEER, {"Reachable": False}])
    monkeypatch.setattr(bd, "_run", lambda cmd, **k: Completed(0, payload, ""))

    got = engine.BdEngine().federation_status("/hive")

    assert got.ok
    ghost, bare = got.peers
    assert not ghost.reachable
    assert ghost.reach_error == "fetch from ghost: no such host"
    assert (ghost.ahead, ghost.behind) == (-1, -1)
    assert bare == engine.FederationPeer(peer="", reachable=False)


def test_federation_status_malformed_json_is_not_ok(monkeypatch):
    monkeypatch.setattr(bd, "_run", lambda cmd, **k: Completed(0, "not json {", ""))

    got = engine.BdEngine().federation_status("/hive")

    assert got == engine.FederationStatus(ok=False, error="parse-error")


def test_federation_status_nonzero_exit_is_not_ok(monkeypatch):
    monkeypatch.setattr(
        bd, "_run", lambda cmd, **k: Completed(1, "", "Error: no beads project found\n")
    )

    got = engine.BdEngine().federation_status("/hive")

    assert not got.ok
    assert "no beads project" in got.error


# ---- BdEngine.list_peers / add_peer — `bd federation list-peers|add-peer` -----------------
# Shapes below verified against a live bd (2026-08): `[{"Name","URL"}]`, `[]` + exit 0 with no
# peers configured, and a second add of the same name exiting 1 "remote already exists".


def test_list_peers_returns_the_configured_names_and_pays_no_network_timeout(monkeypatch):
    calls = []
    payload = json.dumps([{"Name": "origin", "URL": "git+ssh://git@github.com/acme/app.git"}])
    monkeypatch.setattr(
        bd, "_run", lambda cmd, **k: calls.append((cmd, k)) or Completed(0, payload, "")
    )

    got = engine.BdEngine().list_peers("/hive")

    cmd, kwargs = calls[0]
    assert cmd == ["bd", "-C", "/hive", "federation", "list-peers", "--json"]
    assert _sans_env(kwargs) == {
        "check": False,
        "capture": True,
        "timeout": engine.STATE_TIMEOUT,
    }
    assert got == ("origin",)


@pytest.mark.parametrize(
    "res",
    [
        Completed(0, "[]", ""),  # verified: no peers configured is exit 0 with an empty array
        Completed(1, "", "Error: no beads project found\n"),
        Completed(0, "not json {", ""),
        Completed(0, '{"peers": []}', ""),
    ],
)
def test_list_peers_is_empty_when_there_are_none_or_the_call_is_unusable(monkeypatch, res):
    monkeypatch.setattr(bd, "_run", lambda cmd, **k: res)

    assert engine.BdEngine().list_peers("/hive") == ()


def test_add_peer_builds_the_bd_command(monkeypatch):
    calls = []
    monkeypatch.setattr(bd, "_run", lambda cmd, **k: calls.append((cmd, k)) or Completed(0, "", ""))

    got = engine.BdEngine().add_peer("/hive", "origin", "git+ssh://git@github.com/acme/app.git")

    cmd, kwargs = calls[0]
    assert cmd == [
        "bd",
        "-C",
        "/hive",
        "federation",
        "add-peer",
        "origin",
        "git+ssh://git@github.com/acme/app.git",
    ]
    assert _sans_env(kwargs) == {"check": False, "capture": True, "timeout": engine.STATE_TIMEOUT}
    assert got.returncode == 0


# ---- BdEngine.sync_state — parses `bd federation sync --json` defensively -----------------


def _sync_result(**overrides):
    result = {
        "Conflicts": None,
        "ConflictsResolved": False,
        "Fetched": True,
        "Merged": True,
        "Peer": "hub",
        "PulledCommits": 0,
        "PushError": None,
        "Pushed": False,
        "PushedCommits": 0,
    }
    result.update(overrides)
    return result


def test_sync_state_builds_command_with_peer_and_strategy(monkeypatch):
    calls = []
    payload = json.dumps({"peers": ["hub"], "results": [_sync_result()], "schema_version": 1})
    monkeypatch.setattr(
        bd, "_run", lambda cmd, **k: calls.append((cmd, k)) or Completed(0, payload, "")
    )

    got = engine.BdEngine().sync_state("/hive", peer="hub", strategy="theirs")

    cmd, kwargs = calls[0]
    assert cmd == ["bd", "-C", "/hive", "federation", "sync"] + [
        "--peer",
        "hub",
        "--strategy",
        "theirs",
        "--json",
    ]
    assert _sans_env(kwargs) == {
        "check": False,
        "capture": True,
        "timeout": engine.FEDERATION_TIMEOUT * 2,
    }
    assert got == engine.SyncOutcome(ok=True)


def test_sync_state_clean_sync_is_ok_and_not_paused(monkeypatch):
    payload = json.dumps({"peers": ["hub"], "results": [_sync_result()], "schema_version": 1})
    monkeypatch.setattr(bd, "_run", lambda cmd, **k: Completed(0, payload, ""))

    assert engine.BdEngine().sync_state("/hive") == engine.SyncOutcome(ok=True)


def test_sync_state_conflicts_without_strategy_pause_with_tables(monkeypatch):
    payload = json.dumps(
        {
            "peers": ["hub"],
            "results": [_sync_result(Conflicts=["issues", "dependencies"], Merged=False)],
            "schema_version": 1,
        }
    )
    monkeypatch.setattr(bd, "_run", lambda cmd, **k: Completed(1, payload, ""))

    got = engine.BdEngine().sync_state("/hive")

    assert got == engine.SyncOutcome(
        ok=False, error="conflicts", paused=True, conflicts=("issues", "dependencies")
    )


def test_sync_state_conflicts_with_strategy_do_not_pause(monkeypatch):
    payload = json.dumps(
        {
            "peers": ["hub"],
            "results": [_sync_result(Conflicts=["issues"], ConflictsResolved=True, Merged=True)],
            "schema_version": 1,
        }
    )
    monkeypatch.setattr(bd, "_run", lambda cmd, **k: Completed(0, payload, ""))

    got = engine.BdEngine().sync_state("/hive", strategy="ours")

    assert got == engine.SyncOutcome(ok=True, conflicts=("issues",))


def _rc0(monkeypatch, result, stderr=""):
    payload = json.dumps({"peers": ["hub"], "results": [result], "schema_version": 1})
    monkeypatch.setattr(bd, "_run", lambda cmd, **k: Completed(0, payload, stderr))


def test_sync_state_merged_false_is_failure_naming_marker(monkeypatch):
    _rc0(monkeypatch, _sync_result(Merged=False))
    got = engine.BdEngine().sync_state("/hive")
    assert not got.ok and "Merged: false" in got.error


def test_sync_state_non_null_error_is_failure_even_when_empty_object(monkeypatch):
    # Real bd serialises a Go error value as `{}` (bh-vje85 E9).
    _rc0(monkeypatch, _sync_result(Merged=True, Error={}))
    got = engine.BdEngine().sync_state("/hive")
    assert not got.ok and "Error" in got.error


def test_sync_state_null_error_stays_ok(monkeypatch):
    _rc0(monkeypatch, _sync_result(Error=None))
    assert engine.BdEngine().sync_state("/hive").ok


def test_sync_state_cross_line_is_failure(monkeypatch):
    _rc0(monkeypatch, _sync_result(), stderr="note\n✗ merge refused\n")
    got = engine.BdEngine().sync_state("/hive")
    assert not got.ok and "✗" in got.error


def test_sync_state_conflict_strategy_with_merged_false_is_failure(monkeypatch):
    _rc0(monkeypatch, _sync_result(Conflicts=["issues"], Error={}, Merged=False))
    got = engine.BdEngine().sync_state("/hive", strategy="ours")
    assert not got.ok


def test_sync_state_timeout_is_not_ok(monkeypatch):
    def raise_timeout(cmd, **k):
        raise subprocess.TimeoutExpired(cmd, k.get("timeout"))

    monkeypatch.setattr(bd, "_run", raise_timeout)

    assert engine.BdEngine().sync_state("/hive") == engine.SyncOutcome(ok=False, error="timeout")


def test_sync_state_error_json_surfaces_bd_error(monkeypatch):
    payload = json.dumps({"error": "fetch failed: unknown remote", "schema_version": 1})
    monkeypatch.setattr(bd, "_run", lambda cmd, **k: Completed(1, payload, ""))

    got = engine.BdEngine().sync_state("/hive")

    assert got == engine.SyncOutcome(ok=False, error="fetch failed: unknown remote")


def test_sync_state_marks_bds_no_peer_towns_verdict_as_a_state_not_a_fault(monkeypatch):
    """bd federates with peer TOWNS (other beads instances) and deliberately excludes the
    upstream dolt remote `origin`, so a hive whose only remote is upstream correctly reports
    this. Verbatim from the bd binary — classified, not merely surfaced, so callers can skip
    rather than fail (bh-libi)."""
    err = "no federation peers configured (use 'bd federation add-peer' to add peers)"
    monkeypatch.setattr(bd, "_run", lambda cmd, **k: Completed(1, json.dumps({"error": err}), ""))

    got = engine.BdEngine().sync_state("/hive")

    assert got == engine.SyncOutcome(ok=False, error=err, no_peers=True)


def test_sync_state_malformed_output_falls_back_to_stderr_tail(monkeypatch):
    monkeypatch.setattr(
        bd, "_run", lambda cmd, **k: Completed(1, "garbage", "panic: dolt exploded\n")
    )

    got = engine.BdEngine().sync_state("/hive")

    assert got == engine.SyncOutcome(ok=False, error="panic: dolt exploded")


# ---- bd.run/bd.json route through the seam (transitively covers work/plan/report/triage) ---


def test_bd_run_routes_through_get_engine(monkeypatch):
    calls = []

    class FakeEngine:
        def invoke(self, args, **kwargs):
            calls.append((args, kwargs))
            return Completed(0, "faked", "")

    monkeypatch.setattr(engine, "get_engine", lambda: FakeEngine())

    res = bd.run(["list"], "/hive", actor="dev/a", capture=True)

    assert calls == [
        (
            ["list"],
            {
                "cwd": "/hive",
                "actor": "dev/a",
                "capture": True,
                "text_input": None,
                "pin_process_cwd": False,
                "timeout": engine.STATE_TIMEOUT,
                "env": None,
                "hive_aware": True,
                "no_work_markers": (),
            },
        )
    ]
    assert res.stdout == "faked"


# bh-h67tf: the bd passthrough sizes long store transfers instead of cutting them at 120s.


@pytest.mark.parametrize(
    "args, long",
    [
        (["dolt", "push"], True),
        (["dolt", "pull"], True),
        (["dolt", "clone", "x"], True),
        (["bootstrap"], True),
        (["backup", "sync"], True),
        (["backup", "restore", "p"], True),
        (["list", "--json"], False),
        (["dolt", "commit"], False),
        (["backup", "status"], False),
    ],
)
def test_transfer_timeout_per_command_class(args, long, monkeypatch):
    monkeypatch.setattr(engine, "_state_store_bytes", lambda _cwd: 3 * 1024**3)
    info = engine.transfer_timeout(args, "/hive", env={})
    if long:
        assert info.seconds == engine.FSCK_TIMEOUT + 180 + engine.TRANSFER_MARGIN
        assert info.seconds > engine.STATE_TIMEOUT
    else:
        assert info.seconds == engine.STATE_TIMEOUT
        assert not info.raise_hint


def test_transfer_timeout_default_cap_does_not_shrink(monkeypatch):
    monkeypatch.setattr(engine, "_state_store_bytes", lambda _cwd: 100 * 1024**3)
    info = engine.transfer_timeout(["dolt", "push"], "/hive", env={})
    assert info.seconds == engine.MAX_FSCK_TIMEOUT + engine.TRANSFER_MARGIN


def test_transfer_timeout_cap_from_env(monkeypatch):
    monkeypatch.setattr(engine, "_state_store_bytes", lambda _cwd: 100 * 1024**3)
    by_env = engine.transfer_timeout(["dolt", "push"], "/h", env={engine.CAP_ENV: "30m"})
    assert by_env.seconds == 1800 + engine.TRANSFER_MARGIN
    assert engine.CAP_ENV in by_env.source


@pytest.mark.parametrize("value, fsck", [("30m", 1800), ("900", 900), ("1h30m", 5400)])
def test_transfer_timeout_honours_beads_fsck_timeout(value, fsck, monkeypatch):
    monkeypatch.setattr(engine, "_state_store_bytes", lambda _cwd: 0)
    info = engine.transfer_timeout(["dolt", "push"], "/h", env={"BEADS_FSCK_TIMEOUT": value})
    assert info.seconds == fsck + engine.TRANSFER_MARGIN
    assert "BEADS_FSCK_TIMEOUT" in info.source


def test_transfer_timeout_cwd_none_default_path_resolves_process_cwd(tmp_path, monkeypatch):
    seen = []
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(store_locator, "database_dir", lambda cwd: seen.append(cwd) or tmp_path)
    info = engine.transfer_timeout(["dolt", "push"], None, env={})
    assert seen == [tmp_path]
    assert info.seconds == engine.FSCK_TIMEOUT + engine.TRANSFER_MARGIN


def test_transfer_timeout_unresolvable_store_falls_back_to_cap(monkeypatch):
    def boom(_cwd):
        raise TypeError("unresolvable")

    monkeypatch.setattr(store_locator, "database_dir", boom)
    info = engine.transfer_timeout(["dolt", "push"], None, env={})
    assert info.seconds == engine.MAX_FSCK_TIMEOUT + engine.TRANSFER_MARGIN


def test_transfer_timeout_ignores_garbage_fsck_value(monkeypatch):
    monkeypatch.setattr(engine, "_state_store_bytes", lambda _cwd: 0)
    info = engine.transfer_timeout(["dolt", "push"], "/h", env={"BEADS_FSCK_TIMEOUT": "soon"})
    assert info.seconds == engine.FSCK_TIMEOUT + engine.TRANSFER_MARGIN


def test_passthrough_timeout_message_names_source_and_supported_path(monkeypatch):
    monkeypatch.setattr(engine, "_state_store_bytes", lambda _cwd: 0)

    def boom(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])

    monkeypatch.setattr(bd, "_run", boom)
    info = engine.transfer_timeout(["dolt", "push"], "/h", env={})
    res = engine.BdEngine().invoke(
        ["dolt", "push"], cwd="/h", capture=True, timeout=info.seconds, timeout_info=info
    )
    assert res.returncode == 124
    assert "timed out after 360s" in res.stderr
    assert info.source in res.stderr
    assert "BEADS_FSCK_TIMEOUT" in res.stderr and "BH_STATE_TIMEOUT_CAP" in res.stderr
    assert "bh hive sync remotes <hive> --push" in res.stderr


def test_short_command_timeout_message_unchanged(monkeypatch):
    def boom(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])

    monkeypatch.setattr(bd, "_run", boom)
    res = engine.BdEngine().invoke(["list"], cwd="/h", capture=True)
    assert res.stderr == "bd list timed out after 120s"


def test_bd_run_one_passes_sized_timeout_only_for_long_transfers(monkeypatch):
    seen = []
    monkeypatch.setattr(
        bd, "run", lambda args, cwd, **k: seen.append((list(args), k)) or Completed(0, "", "")
    )
    monkeypatch.setattr(engine, "_state_store_bytes", lambda _cwd: 0)
    monkeypatch.setattr(bd.guard, "bd_write_refusal", lambda *a, **k: "")
    monkeypatch.setattr(bd, "wisp_cleanup_refusal", lambda *a, **k: "")
    monkeypatch.delenv("BEADS_FSCK_TIMEOUT", raising=False)
    monkeypatch.delenv("BH_STATE_TIMEOUT_CAP", raising=False)

    bd._run_one(["dolt", "push"], "/hive", {})
    bd._run_one(["list"], "/hive", {})

    assert seen[0][1]["timeout"] == engine.FSCK_TIMEOUT + engine.TRANSFER_MARGIN
    assert "timeout" not in seen[1][1]


def _run_one_env(monkeypatch, args, *, fsck=None):
    seen = []
    monkeypatch.setattr(bd, "run", lambda a, cwd, **k: seen.append(k) or Completed(0, "", ""))
    monkeypatch.setattr(engine, "_state_store_bytes", lambda _cwd: 2 * 1024**3)
    monkeypatch.setattr(bd.guard, "bd_write_refusal", lambda *a, **k: "")
    monkeypatch.setattr(bd, "wisp_cleanup_refusal", lambda *a, **k: "")
    monkeypatch.delenv("BH_STATE_TIMEOUT_CAP", raising=False)
    if fsck is None:
        monkeypatch.delenv("BEADS_FSCK_TIMEOUT", raising=False)
    else:
        monkeypatch.setenv("BEADS_FSCK_TIMEOUT", fsck)
    bd._run_one(args, "/hive", {})
    return seen[0]


@pytest.mark.parametrize("args", [["dolt", "push"], ["dolt", "pull"], ["dolt", "clone", "u"]])
def test_passthrough_child_env_carries_computed_fsck_allowance(args, monkeypatch):
    kw = _run_one_env(monkeypatch, args)
    fsck = engine.FSCK_TIMEOUT + 120
    assert kw["env"]["BEADS_FSCK_TIMEOUT"] == str(fsck)
    assert kw["timeout"] == fsck + engine.TRANSFER_MARGIN


def test_passthrough_child_env_keeps_explicit_fsck_value(monkeypatch):
    kw = _run_one_env(monkeypatch, ["dolt", "push"], fsck="30m")
    assert kw["env"]["BEADS_FSCK_TIMEOUT"] == "30m"
    assert kw["timeout"] == 1800 + engine.TRANSFER_MARGIN


def test_passthrough_short_verb_env_unchanged(monkeypatch):
    kw = _run_one_env(monkeypatch, ["list"])
    assert "env" not in kw and "timeout" not in kw


def test_pull_state_child_env_carries_fsck_allowance(monkeypatch):
    kwargs = []
    monkeypatch.setattr(engine, "_state_store_bytes", lambda _cwd: 0)
    monkeypatch.delenv("BEADS_FSCK_TIMEOUT", raising=False)
    monkeypatch.setattr(bd, "_run", lambda cmd, **k: kwargs.append(k) or Completed(0, "", ""))
    engine.BdEngine().pull_state("/hive")
    pulls = [k for k in kwargs if k.get("env")]
    assert pulls and pulls[-1]["env"]["BEADS_FSCK_TIMEOUT"] == str(engine.FSCK_TIMEOUT)


def test_clone_remote_child_env_carries_fsck_allowance(tmp_path, monkeypatch):
    kwargs = []
    monkeypatch.setattr(engine, "_state_store_bytes", lambda _cwd: 0)
    monkeypatch.delenv("BEADS_FSCK_TIMEOUT", raising=False)
    monkeypatch.setattr(bd, "_run", lambda cmd, **k: kwargs.append(k) or Completed(0, "", ""))
    engine.BdEngine().clone_remote(tmp_path, "file:///srv/r")
    assert kwargs and kwargs[-1]["env"]["BEADS_FSCK_TIMEOUT"] == str(engine.FSCK_TIMEOUT)


# ---- bh-0j84u0: bh's own bd calls never inherit bd's unfenced dolt auto-push ---------------


def test_invoke_and_bd_run_carry_auto_push_off(monkeypatch):
    calls = []
    monkeypatch.setattr(bd, "_run", lambda cmd, **k: calls.append(k) or Completed(0, "", ""))
    monkeypatch.delenv("BD_DOLT_AUTO_PUSH", raising=False)

    engine.BdEngine().invoke(["show", "x-1"], cwd="/hive", capture=True)
    bd.run(["show", "x-1"], "/hive", capture=True)

    assert [k["env"]["BD_DOLT_AUTO_PUSH"] for k in calls] == ["false", "false"]


def test_user_set_auto_push_true_is_overridden_with_a_debug_line(monkeypatch, caplog):
    calls = []
    monkeypatch.setattr(bd, "_run", lambda cmd, **k: calls.append(k) or Completed(0, "", ""))
    monkeypatch.setenv("BD_DOLT_AUTO_PUSH", "true")

    with caplog.at_level("DEBUG", logger="beadhive.engine"):
        bd.run(["show", "x-1"], "/hive", capture=True)
        bd.run(["show", "x-1"], "/hive", capture=True, env={"BD_DOLT_AUTO_PUSH": "true", "A": "1"})

    assert [k["env"]["BD_DOLT_AUTO_PUSH"] for k in calls] == ["false", "false"]
    assert calls[1]["env"]["A"] == "1"
    assert sum("overriding BD_DOLT_AUTO_PUSH" in r.getMessage() for r in caplog.records) == 2


def test_serve_supervisor_spawns_bd_with_auto_push_off(monkeypatch, tmp_path):
    from beadhive_beads_client import service

    seen = {}
    monkeypatch.setenv("BD_DOLT_AUTO_PUSH", "true")
    monkeypatch.setattr(service.subprocess, "Popen", lambda argv, **k: seen.update(k))
    spec = type(
        "S",
        (),
        {
            "bd_executable": "bd",
            "repo_root": tmp_path,
            "paths": type("P", (), {"log": tmp_path / "log"})(),
        },
    )()

    service._spawn(spec, tmp_path / "tok", 1234)

    assert seen["env"]["BD_DOLT_AUTO_PUSH"] == "false"
