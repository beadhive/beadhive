"""`ws doctor` self-checks.

Real git in tmp_path + a faked `bd`, same seam as test_work.py: `bd` is reached only through
`ws.bd._run` (doctor's bd queries run via `bd.show` → `bd.json`), so patching that one symbol fakes
Beads while every git op runs for real. The `hive`/`fakebd` fixtures and `_git` helper are reused
from test_work (noqa F811: pytest resolves the imported fixtures by name in the test signature).
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from beadhive import (
    config,
    daemon_auth,
    daemon_config,
    daemon_supervisor,
    doctor,
    dolt_health,
    git_identity,
    hitch_plugin,
    hosts,
    safety,
    worktree,
)
from beadhive.daemon_config import DaemonConfigurationError, HostDaemonConfig
from beadhive.daemon_contract import AuthScope
from beadhive.metadata import RepoMetadata
from beadhive.safety import Category
from test_work import (  # noqa: F401 — fixtures resolved by name
    _git,
    fake_build_verifier,
    fakebd,
    hive,
)

# The build verifier is incidental to these tests; keep the verifier out of doctor_payload.
pytestmark = [
    pytest.mark.usefixtures("fake_build_verifier"),
    pytest.mark.reads_host(kinds=["proc", "git-global"]),
]


def _mol_branch(main, epic):
    """Create a wt/bead/epic/<epic> container branch in the main clone (only the ref matters)."""
    _git("branch", f"{worktree._BEAD_PREFIX}epic/{epic}", cwd=main)


def test_orphan_lists_closed_epic_branch_not_open(hive, fakebd):  # noqa: F811
    # Arrange: two container branches — one epic closed (orphaned), one still open (active).
    _mol_branch(hive.main, "mr-1")
    _mol_branch(hive.main, "mr-2")
    fakebd.seed("mr-1", status="closed")
    fakebd.seed("mr-2", status="open")

    # Act
    orphans = doctor._orphan_container_branches(config.load())

    # Assert: only the closed-epic branch is reported.
    assert orphans == [("mr", "wt/bead/epic/mr-1")]


def test_orphan_empty_when_no_mol_branches(hive, fakebd):  # noqa: F811
    assert doctor._orphan_container_branches(config.load()) == []


def test_section_renders_clean_line_when_none(hive, fakebd, capsys):  # noqa: F811
    doctor._section_molecules(config.load())
    out = capsys.readouterr().out
    assert "# Molecule branches (0 orphaned)" in out
    assert "✓ none" in out


def test_section_lists_orphan(hive, fakebd, capsys):  # noqa: F811
    _mol_branch(hive.main, "mr-1")
    fakebd.seed("mr-1", status="closed")
    doctor._section_molecules(config.load())
    out = capsys.readouterr().out
    assert "# Molecule branches (1 orphaned)" in out
    assert "wt/bead/epic/mr-1" in out
    assert "delete manually" in out


# ---- workspace root: ownership + seed state ---------------------------------


def test_data_config_internal_seed_state(tmp_path, monkeypatch):
    monkeypatch.setattr(doctor, "workspace_mode", lambda root: "internal")
    assert doctor._data_config({}, tmp_path)["workspace_seeded"] is False
    (tmp_path / "workspace.toml").write_text("")
    assert doctor._data_config({}, tmp_path)["workspace_seeded"] is True


def test_data_config_external_is_never_owned_for_seeding(tmp_path, monkeypatch):
    monkeypatch.setattr(doctor, "workspace_mode", lambda root: "external")
    data = doctor._data_config({}, tmp_path)
    assert data["workspace_mode"] == "external"
    assert data["workspace_seeded"] is True


def _workspace_config_section(*, mode, seeded, root="/x/ws"):
    return {
        "config_path": "/x/config.yaml",
        "workspace_root": root,
        "workspace_mode": mode,
        "workspace_seeded": seeded,
        "git_workspace": {"enabled": False, "sources": []},
    }


def test_render_config_offers_internal_seed_but_not_external(capsys):
    doctor._render_config(_workspace_config_section(mode="internal", seeded=False))
    assert "missing or unseeded" in capsys.readouterr().out
    doctor._render_config(_workspace_config_section(mode="external", seeded=False))
    assert "missing or unseeded" not in capsys.readouterr().out


def test_offer_workspace_init_noops_when_seeded_external_or_noninteractive(monkeypatch):
    calls = []
    monkeypatch.setattr(doctor.gitworkspace, "ensure_seeded", lambda root: calls.append(root))
    doctor._offer_workspace_init(_workspace_config_section(mode="internal", seeded=True))
    doctor._offer_workspace_init(_workspace_config_section(mode="external", seeded=False))
    monkeypatch.setattr(doctor, "_is_interactive", lambda: False)
    doctor._offer_workspace_init(_workspace_config_section(mode="internal", seeded=False))
    assert calls == []


def test_offer_workspace_init_requires_consent(tmp_path, monkeypatch):
    root = tmp_path / "ws"
    monkeypatch.setattr(doctor, "_is_interactive", lambda: True)
    monkeypatch.setattr(doctor.typer, "confirm", lambda *args, **kwargs: False)
    doctor._offer_workspace_init(
        _workspace_config_section(mode="internal", seeded=False, root=str(root))
    )
    assert not root.exists()

    monkeypatch.setattr(doctor.typer, "confirm", lambda *args, **kwargs: True)
    doctor._offer_workspace_init(
        _workspace_config_section(mode="internal", seeded=False, root=str(root))
    )
    assert (root / "workspace.toml").is_file()


def test_doctor_names_orphan_safety_ref(hive, fakebd):  # noqa: F811
    branch = "wt/bead/issue/mr-gone"
    _git("branch", branch, cwd=hive.main)
    safety_ref = f"{branch}.refine-20260902T031122Z"
    _git("branch", safety_ref, cwd=hive.main)

    warnings = doctor._orphan_safety_ref_warnings(config.load())

    assert len(warnings) == 1
    assert safety_ref in warnings[0]
    assert "mr-gone does not resolve" in warnings[0]
    assert "not prune authority" in warnings[0]


def test_doctor_does_not_call_a_resolvable_safety_ref_orphan(hive, fakebd):  # noqa: F811
    fakebd.seed("mr-live", title="t")
    branch = "wt/bead/issue/mr-live"
    _git("branch", branch, cwd=hive.main)
    _git("branch", f"{branch}.premerge-20260902T031123Z-abcd", cwd=hive.main)

    assert doctor._orphan_safety_ref_warnings(config.load()) == []


def test_doctor_resolves_many_safety_refs_with_one_bead_snapshot(hive, fakebd):  # noqa: F811
    fakebd.seed("mr-live", title="t")
    for bead_id in ("mr-live", "mr-gone"):
        branch = f"wt/bead/issue/{bead_id}"
        _git("branch", branch, cwd=hive.main)
        for second in ("22", "23", "24"):
            _git("branch", f"{branch}.refine-20260902T0311{second}Z", cwd=hive.main)
    fakebd.calls.clear()

    warnings = doctor._orphan_safety_ref_warnings(config.load())

    bead_queries = [args for _actor, args in fakebd.calls if args[:1] in (["list"], ["show"])]
    assert bead_queries == [
        [
            "list",
            "--id",
            "mr-gone,mr-live",
            "--all",
            "--include-infra",
            "--limit",
            "0",
            "--brief",
            "--json",
        ]
    ]
    assert len(warnings) == 3
    assert all("mr-gone" in warning for warning in warnings)


# ---- stage 2 shape A: _bulk_epic_closed (bh-xi0m1) --------------------------


def _record_server_mode(main, database="mr"):
    """Persist the metadata a real server-mode hive would have — dolt_mode + a recorded
    server database — so `_bulk_epic_closed` treats it as bulk-eligible."""
    beads = main / ".beads"
    beads.mkdir(exist_ok=True)
    (beads / "metadata.json").write_text(
        json.dumps({"dolt_mode": "server", "dolt_server_database": database})
    )


def _bulk_res(rows):
    class R:
        returncode = 0
        stdout = json.dumps(rows)

    return R()


def test_bulk_epic_closed_reads_every_hive_in_one_call(hive, monkeypatch):  # noqa: F811
    _record_server_mode(hive.main)
    calls = []

    def fake_sql(store, query, **kw):
        calls.append(query)
        return _bulk_res([{"db": "mr", "id": "mr-1", "status": "closed"}])

    monkeypatch.setattr(doctor.fleet, "sql", fake_sql)
    prefix = f"{doctor.worktree._BEAD_PREFIX}epic/"
    candidates = [({"prefix": "mr"}, hive.main, f"{prefix}mr-1")]
    out = doctor._bulk_epic_closed(candidates, prefix)
    assert len(calls) == 1
    assert out == {(str(hive.main), f"{prefix}mr-1"): True}


def test_bulk_epic_closed_drops_an_epic_id_outside_the_identifier_charset(hive, monkeypatch):  # noqa: F811
    """Nothing unvetted reaches the query text — a hostile branch name (git permits backslashes,
    and this server's sql_mode lacks NO_BACKSLASH_ESCAPES, so a trailing backslash can break out
    of the quoted string literal) cannot be a bind parameter."""
    _record_server_mode(hive.main)
    seen = []
    monkeypatch.setattr(doctor.fleet, "sql", lambda s, q, **k: (seen.append(q), _bulk_res([]))[1])
    prefix = f"{doctor.worktree._BEAD_PREFIX}epic/"
    candidates = [({"prefix": "mr"}, hive.main, f"{prefix}mr-1\\")]
    out = doctor._bulk_epic_closed(candidates, prefix)
    assert not seen, "a non-identifier epic id must be dropped, not quoted into the query"
    assert out == {}


def test_orphan_uses_bulk_path_for_a_server_mode_hive_no_bd_show_needed(hive, fakebd, monkeypatch):  # noqa: F811
    """The point of this bead: a server-mode hive's epic-closed check is answered without a
    per-branch `bd show`."""
    _record_server_mode(hive.main)
    _mol_branch(hive.main, "mr-1")

    def fake_sql(store, query, **kw):
        return _bulk_res([{"db": "mr", "id": "mr-1", "status": "closed"}])

    monkeypatch.setattr(doctor.fleet, "sql", fake_sql)
    # No fakebd.seed("mr-1", ...) — if the code fell back to `bd show` for this branch, `bd`
    # would report the bead unknown (None) and it would NOT show up as orphaned.
    orphans = doctor._orphan_container_branches(config.load())
    assert orphans == [("mr", "wt/bead/epic/mr-1")]


def test_orphan_embedded_mode_hive_falls_back_to_per_hive_bd_show(hive, fakebd, monkeypatch):  # noqa: F811
    """AC: embedded-mode hives have no shared-server database, so they keep the per-hive
    `bd show` path — exercised, not assumed."""
    beads = hive.main / ".beads"
    beads.mkdir(exist_ok=True)
    (beads / "metadata.json").write_text(json.dumps({"dolt_mode": "embedded"}))
    _mol_branch(hive.main, "mr-1")
    fakebd.seed("mr-1", status="closed")

    def _must_not_query(*_a, **_k):
        pytest.fail("embedded-mode hive must not be bulk-queried")

    monkeypatch.setattr(doctor.fleet, "sql", _must_not_query)
    orphans = doctor._orphan_container_branches(config.load())
    assert orphans == [("mr", "wt/bead/epic/mr-1")]


# ---- prefix mismatches section (bh-6h1m) ------------------------------------


@pytest.fixture
def prefix_hive(tmp_path, monkeypatch):
    """A registered hive with a real `.beads/` dir (no git needed — `_data_prefix_mismatches`
    only stats the directory and shells to `bd`, both faked/real here)."""
    ws_root = tmp_path / "ws"
    main = ws_root / "github" / "myorg" / "myrepo"
    (main / ".beads").mkdir(parents=True)
    monkeypatch.setenv("GIT_WORKSPACE", str(ws_root))
    return SimpleNamespace(main=main)


def _cfg_one_hive(prefix="mr"):
    return {
        "managed_repos": [
            {
                "provider": "github",
                "org": "myorg",
                "repo": "myrepo",
                "prefix": prefix,
                "kind": "personal",
            },
        ]
    }


def test_data_prefix_mismatches_reports_divergence(prefix_hive, monkeypatch):
    monkeypatch.setattr(doctor.bd, "json", lambda args, cwd: {"value": "ah2-"})
    data = doctor._data_prefix_mismatches(_cfg_one_hive("ah"))
    assert data == [
        {
            "hive": "github/myorg/myrepo",
            "registry_prefix": "ah",
            "db_prefix": "ah2",
            "remediation": "bh hive repair --hive github/myorg/myrepo --prefix ah --yes",
        }
    ]


def test_data_prefix_mismatches_empty_when_consistent(prefix_hive, monkeypatch):
    monkeypatch.setattr(doctor.bd, "json", lambda args, cwd: {"value": "mr"})
    assert doctor._data_prefix_mismatches(_cfg_one_hive("mr")) == []


def test_data_prefix_mismatches_skips_missing_beads_dir(tmp_path, monkeypatch):
    """No local checkout under the hive path — nothing to compare, so it's silently skipped
    (the generic Warnings section already flags a missing checkout)."""
    monkeypatch.setenv("GIT_WORKSPACE", str(tmp_path / "ws"))
    called = []
    monkeypatch.setattr(doctor.bd, "json", lambda args, cwd: called.append(cwd) or {"value": "x"})
    assert doctor._data_prefix_mismatches(_cfg_one_hive("mr")) == []
    assert called == []  # never even asked bd — the .beads/ check short-circuits first


def test_data_prefix_mismatches_skips_unreadable_db_prefix(prefix_hive, monkeypatch):
    monkeypatch.setattr(doctor.bd, "json", lambda args, cwd: None)
    assert doctor._data_prefix_mismatches(_cfg_one_hive("mr")) == []


def test_data_prefix_mismatches_skips_unparseable_prefix(prefix_hive, monkeypatch):
    """An invalid prefix on either side isn't this check's problem — `normalize_prefix` raising
    is swallowed rather than propagated."""
    monkeypatch.setattr(doctor.bd, "json", lambda args, cwd: {"value": ""})
    assert doctor._data_prefix_mismatches(_cfg_one_hive("mr")) == []


def test_render_prefix_mismatches_clean_when_empty(capsys):
    doctor._render_prefix_mismatches([])
    out = capsys.readouterr().out
    assert "# Prefix mismatches (0)" in out
    assert "✓ none" in out


def test_render_prefix_mismatches_shows_fix_command(capsys):
    doctor._render_prefix_mismatches(
        [
            {
                "hive": "github/myorg/myrepo",
                "registry_prefix": "ah",
                "db_prefix": "ah2",
                "remediation": "bh hive repair --hive github/myorg/myrepo --prefix ah --yes",
            }
        ]
    )
    out = capsys.readouterr().out
    assert "# Prefix mismatches (1)" in out
    assert "github/myorg/myrepo" in out
    assert "registry='ah'" in out
    assert "db='ah2'" in out
    assert "fix: bh hive repair --hive github/myorg/myrepo --prefix ah --yes" in out


def test_section_prefix_mismatches_renders_end_to_end(prefix_hive, monkeypatch, capsys):
    monkeypatch.setattr(doctor.bd, "json", lambda args, cwd: {"value": "ah2"})
    doctor._section_prefix_mismatches(_cfg_one_hive("ah"))
    out = capsys.readouterr().out
    assert "# Prefix mismatches (1)" in out
    assert "db='ah2'" in out


def _cfg_many_hives(n):
    return {
        "managed_repos": [
            {
                "provider": "github",
                "org": "myorg",
                "repo": f"repo{i}",
                "prefix": f"p{i}",
                "kind": "personal",
            }
            for i in range(n)
        ]
    }


def test_data_prefix_mismatches_concurrent_preserves_order_and_skips(tmp_path, monkeypatch):
    """bh-3qo60: the `bd config get` reads run in a thread pool now, not sequentially — the
    reported list must still come back in registry order regardless of which thread finishes
    first, and a hive whose read fails/mismatches must still be silently skipped rather than
    crashing or corrupting a sibling's result."""
    import random
    import time as time_mod

    ws_root = tmp_path / "ws"
    n = 14
    for i in range(n):
        (ws_root / "github" / "myorg" / f"repo{i}" / ".beads").mkdir(parents=True)
    monkeypatch.setenv("GIT_WORKSPACE", str(ws_root))

    def fake_json(args, cwd):
        # jitter completion order across threads
        time_mod.sleep(random.uniform(0, 0.01))
        repo = cwd.name
        i = int(repo.removeprefix("repo"))
        if i == 3:
            return None  # unreadable -> skipped
        if i == 5:
            return {"value": ""}  # unparseable -> skipped
        if i % 2 == 0:
            return {"value": f"p{i}"}  # matches registry -> not a mismatch
        return {"value": f"p{i}x"}  # diverges -> mismatch

    monkeypatch.setattr(doctor.bd, "json", fake_json)
    data = doctor._data_prefix_mismatches(_cfg_many_hives(n))

    # Every odd i diverges except the two skip cases (3, 5): 1, 7, 9, 11, 13. A scrambled
    # completion order only flips one adjacent pair undetected, so this many discriminating
    # positions is needed to make a wrong-order implementation fail reliably (not just ~50%).
    assert [m["hive"] for m in data] == [
        "github/myorg/repo1",
        "github/myorg/repo7",
        "github/myorg/repo9",
        "github/myorg/repo11",
        "github/myorg/repo13",
    ]


# ---- prefix mismatches: shape A + embedded-mode fallback (bh-a8sox) ---------


def test_data_prefix_mismatches_uses_bulk_read_for_server_mode_hives(prefix_hive, monkeypatch):
    """A server-mode hive with a recorded database name is answered from the ONE bulk query —
    `bd config get` must not be spawned for it at all."""
    monkeypatch.setattr(doctor.store_locator, "is_embedded_mode", lambda path: False)
    monkeypatch.setattr(doctor.store_locator, "recorded_server_database", lambda path: "myrepo")
    monkeypatch.setattr(
        doctor.dolt_health, "bulk_issue_prefixes", lambda targets, **k: {targets[0][0]: "ah2-"}
    )

    def _no_spawn(args, cwd):
        raise AssertionError("a hive answered by the bulk read must not fall back to bd config get")

    monkeypatch.setattr(doctor.bd, "json", _no_spawn)
    data = doctor._data_prefix_mismatches(_cfg_one_hive("ah"))
    assert data == [
        {
            "hive": "github/myorg/myrepo",
            "registry_prefix": "ah",
            "db_prefix": "ah2",
            "remediation": "bh hive repair --hive github/myorg/myrepo --prefix ah --yes",
        }
    ]


def test_data_prefix_mismatches_falls_back_per_hive_when_bulk_omits_a_hive(
    prefix_hive, monkeypatch
):
    """Server-mode, but the bulk query didn't answer for this hive (e.g. it returned no row) —
    falls back to the per-hive `bd config get`, same as an embedded-mode hive would."""
    monkeypatch.setattr(doctor.store_locator, "is_embedded_mode", lambda path: False)
    monkeypatch.setattr(doctor.store_locator, "recorded_server_database", lambda path: "myrepo")
    monkeypatch.setattr(doctor.dolt_health, "bulk_issue_prefixes", lambda targets, **k: {})
    monkeypatch.setattr(doctor.bd, "json", lambda args, cwd: {"value": "ah2"})
    data = doctor._data_prefix_mismatches(_cfg_one_hive("ah"))
    assert data == [
        {
            "hive": "github/myorg/myrepo",
            "registry_prefix": "ah",
            "db_prefix": "ah2",
            "remediation": "bh hive repair --hive github/myorg/myrepo --prefix ah --yes",
        }
    ]


def test_data_prefix_mismatches_embedded_hive_skips_bulk_and_uses_fallback(
    prefix_hive, monkeypatch
):
    """An embedded-mode hive has no database on the shared server to qualify — it must never be
    offered to the bulk read, and is answered entirely by the per-hive fallback."""
    monkeypatch.setattr(doctor.store_locator, "is_embedded_mode", lambda path: True)
    seen_targets = []
    monkeypatch.setattr(
        doctor.dolt_health,
        "bulk_issue_prefixes",
        lambda targets, **k: (seen_targets.extend(targets), {})[1],
    )
    monkeypatch.setattr(doctor.bd, "json", lambda args, cwd: {"value": "ah2"})
    data = doctor._data_prefix_mismatches(_cfg_one_hive("ah"))
    assert seen_targets == [], "an embedded-mode hive must not be passed to the bulk read"
    assert data == [
        {
            "hive": "github/myorg/myrepo",
            "registry_prefix": "ah",
            "db_prefix": "ah2",
            "remediation": "bh hive repair --hive github/myorg/myrepo --prefix ah --yes",
        }
    ]


def test_collect_includes_prefix_mismatches(hive, fakebd):  # noqa: F811
    """No local `.beads/` checkout in the plain `hive` fixture, so the section is empty — this
    just pins that `_collect` wires the key through end to end."""
    payload = doctor.doctor_payload()
    assert payload["prefix_mismatches"] == []


# ---- node_id section (bh-y85rj) ----------------------------------------------


def _fake_node_id_reads(monkeypatch, sync_remote, node_id):
    """Fake the two reads `_data_node_id` makes. Since bh-i6e5g the per-hive `sync.remote` is a
    plain `.beads/config.yaml` read (`bd.sync_remote`), not a `bd config get` spawn; only the
    host-wide `node_id` still goes through bd."""
    monkeypatch.setattr(doctor.bd, "sync_remote", lambda cwd: sync_remote)

    def fake(args, cwd):
        if args == ["config", "get", "node_id"]:
            return {"value": node_id}
        raise AssertionError(args)

    monkeypatch.setattr(doctor.bd, "json", fake)


def test_data_node_id_resolved_from_config_when_set(prefix_hive, monkeypatch):
    _fake_node_id_reads(monkeypatch, "git+ssh://x", "host-1")
    data = doctor._data_node_id(_cfg_one_hive("mr"))
    assert data["resolved"] == "host-1"
    assert data["source"] == "config"
    assert data["remote_hives"] == ["github/myorg/myrepo"]
    assert data["remediation"] == ""


def test_data_node_id_env_override_wins_and_skips_the_config_read(prefix_hive, monkeypatch):
    monkeypatch.setenv("BEADS_NODE_ID", "env-host")

    monkeypatch.setattr(doctor.bd, "sync_remote", lambda cwd: "git+ssh://x")

    def fake(args, cwd):
        raise AssertionError(f"should not read node_id config when env is set: {args}")

    monkeypatch.setattr(doctor.bd, "json", fake)
    data = doctor._data_node_id(_cfg_one_hive("mr"))
    assert data["resolved"] == "env-host"
    assert data["source"] == "BEADS_NODE_ID"


def test_data_node_id_unset_and_no_remote_wired_is_quiet(prefix_hive, monkeypatch):
    _fake_node_id_reads(monkeypatch, "", "")
    data = doctor._data_node_id(_cfg_one_hive("mr"))
    assert data == {"resolved": "", "source": "", "remote_hives": [], "remediation": ""}


def test_data_node_id_unset_with_remote_wired_names_the_fix(prefix_hive, monkeypatch):
    _fake_node_id_reads(monkeypatch, "git+ssh://x", "")
    data = doctor._data_node_id(_cfg_one_hive("mr"))
    assert data["resolved"] == ""
    assert data["remote_hives"] == ["github/myorg/myrepo"]
    assert data["remediation"] == "bh hive repair --hive github/myorg/myrepo --node-id --yes"


def test_render_node_id_ok_line_when_resolved(capsys):
    doctor._render_node_id(
        {"resolved": "host-1", "source": "config", "remote_hives": [], "remediation": ""}
    )
    assert "node_id='host-1'" in capsys.readouterr().out


def test_render_node_id_quiet_when_unset_and_no_remote(capsys):
    doctor._render_node_id({"resolved": "", "source": "", "remote_hives": [], "remediation": ""})
    out = capsys.readouterr().out
    assert "✓" in out
    assert "✗" not in out


def test_render_node_id_loud_when_unset_and_remote_wired(capsys):
    doctor._render_node_id(
        {
            "resolved": "",
            "source": "",
            "remote_hives": ["github/myorg/myrepo"],
            "remediation": "bh hive repair --hive github/myorg/myrepo --node-id --yes",
        }
    )
    out = capsys.readouterr().out
    assert "✗" in out
    assert "github/myorg/myrepo" in out
    assert "fix: bh hive repair --hive github/myorg/myrepo --node-id --yes" in out


# ---- beads.role section (bh-f3blt) -------------------------------------------


def test_data_beads_role_flags_mismatch(prefix_hive, monkeypatch):
    monkeypatch.setattr(doctor.bd, "beads_role", lambda cwd: "maintainer")
    data = doctor._data_beads_role(_cfg_one_hive("mr"))  # kind=personal -> contributor
    assert data == [
        {
            "hive": "github/myorg/myrepo",
            "kind": "personal",
            "expected": "contributor",
            "actual": "maintainer",
            "remediation": "bh hive repair --hive github/myorg/myrepo --role --yes",
        }
    ]


def test_data_beads_role_flags_unset(prefix_hive, monkeypatch):
    monkeypatch.setattr(doctor.bd, "beads_role", lambda cwd: "")
    data = doctor._data_beads_role(_cfg_one_hive("mr"))
    assert data[0]["actual"] == ""


def test_data_beads_role_empty_when_matching(prefix_hive, monkeypatch):
    monkeypatch.setattr(doctor.bd, "beads_role", lambda cwd: "contributor")
    assert doctor._data_beads_role(_cfg_one_hive("mr")) == []


def test_data_beads_role_reports_missing_checkout_as_unresolvable(tmp_path, monkeypatch):
    """A hive with no local checkout/`.beads` must be flagged explicitly, not silently
    skipped and not left to borrow whatever `bd` happens to answer for the process cwd
    (bh-s08me evidence #5)."""
    monkeypatch.setenv("GIT_WORKSPACE", str(tmp_path / "ws"))
    called = False

    def fail(*a, **k):
        nonlocal called
        called = True
        raise AssertionError("must not shell out for a hive with no local checkout")

    monkeypatch.setattr(doctor.bd, "json", fail)
    monkeypatch.setattr(doctor.bd, "beads_role", fail)
    data = doctor._data_beads_role(_cfg_one_hive("mr"))
    assert not called
    assert data == [
        {
            "hive": "github/myorg/myrepo",
            "kind": "personal",
            "expected": "contributor",
            "actual": None,
            "remediation": (
                f"no local checkout at {tmp_path / 'ws' / 'github' / 'myorg' / 'myrepo'} — "
                "clone it before repairing"
            ),
        }
    ]


def test_render_beads_role_clean_when_none(capsys):
    doctor._render_beads_role([])
    out = capsys.readouterr().out
    assert "# beads.role (0)" in out
    assert "✓ none" in out


def test_render_beads_role_shows_fix_command(capsys):
    doctor._render_beads_role(
        [
            {
                "hive": "github/myorg/myrepo",
                "kind": "personal",
                "expected": "contributor",
                "actual": "maintainer",
                "remediation": "bh hive repair --hive github/myorg/myrepo --role --yes",
            }
        ]
    )
    out = capsys.readouterr().out
    assert "# beads.role (1)" in out
    assert "kind=personal" in out
    assert "fix: bh hive repair --hive github/myorg/myrepo --role --yes" in out


def test_render_beads_role_shows_unresolvable_for_missing_checkout(capsys):
    doctor._render_beads_role(
        [
            {
                "hive": "github/briancripe/observaloop",
                "kind": "personal",
                "expected": "contributor",
                "actual": None,
                "remediation": "no local checkout at /wherever — clone it before repairing",
            }
        ]
    )
    out = capsys.readouterr().out
    assert "actual=unresolvable (no local checkout)" in out
    assert "fix: no local checkout at /wherever — clone it before repairing" in out


def test_collect_includes_node_id_and_beads_role(hive, fakebd):  # noqa: F811
    """No local `.beads/` checkout in the plain `hive` fixture — `beads_role` now reports
    that hive explicitly as unresolvable rather than empty/skipped (bh-s08me); this still
    pins that `_collect` wires both keys through end to end."""
    payload = doctor.doctor_payload()
    assert payload["node_id"]["resolved"] == ""
    assert payload["beads_role"] == [
        {
            "hive": "github/myorg/myrepo",
            "kind": "personal",
            "expected": "contributor",
            "actual": None,
            "remediation": (f"no local checkout at {hive.main} — clone it before repairing"),
        }
    ]


# ---- store engine section (bh-areg.3) ----------------------------------------


def _write_dolt_metadata(hive_dir, **fields):
    (hive_dir / ".beads").mkdir(parents=True, exist_ok=True)
    (hive_dir / ".beads" / "metadata.json").write_text(json.dumps(fields))


@pytest.fixture
def no_host_dolt_servers(monkeypatch):
    """Hermetic running-server inventory: the real scan reads the HOST's process table, which
    includes dolt servers other concurrent tests start (bh-v0f8c). Tests whose subject is not
    zombie detection inject this empty inventory through the `_data_running_servers` seam."""
    empty = {
        "backend": "(unset)",
        "shared_server_dir": "",
        "shared_server_dir_exists": False,
        "authoritative": "",
        "detail": "",
        "servers": [],
        "zombies": [],
    }
    monkeypatch.setattr(doctor, "_data_running_servers", lambda: dict(empty))


def test_data_store_engine_silent_when_no_beads_dir(
    hive,  # noqa: F811
    fakebd,  # noqa: F811
    no_host_dolt_servers,
    monkeypatch,
):
    """The plain `hive` fixture has no `.beads/` checkout — nothing to report, matching the
    acceptance bar's silent-by-default rule."""
    monkeypatch.delenv("BEADS_DOLT_SHARED_SERVER", raising=False)
    assert doctor._data_store_engine(config.load()) == {"relevant": False}


def test_data_store_engine_silent_for_an_all_embedded_fleet(
    prefix_hive, no_host_dolt_servers, monkeypatch
):
    """No new noise for users who never migrate (bh-areg.3's own acceptance bar)."""
    _write_dolt_metadata(prefix_hive.main, dolt_mode="embedded")
    monkeypatch.delenv("BEADS_DOLT_SHARED_SERVER", raising=False)

    assert doctor._data_store_engine(_cfg_one_hive("mr")) == {"relevant": False}


def test_data_store_engine_reports_a_reachable_server_mode_hive(
    prefix_hive, no_host_dolt_servers, monkeypatch
):
    _write_dolt_metadata(prefix_hive.main, dolt_mode="server")
    monkeypatch.delenv("BEADS_DOLT_SHARED_SERVER", raising=False)
    monkeypatch.setattr(
        doctor.dolt_health,
        "probe_shared_server",
        lambda **k: doctor.dolt_health.ProbeResult(True, "127.0.0.1:3308 reachable"),
    )

    data = doctor._data_store_engine(_cfg_one_hive("mr"))

    assert data["relevant"] is True
    assert data["server_mode_hives"] == ["mr"]
    assert data["reachable"] is True
    assert data["mismatches"] == []


def test_data_store_engine_reports_an_unreachable_server_mode_hive(
    prefix_hive, no_host_dolt_servers, monkeypatch
):
    _write_dolt_metadata(prefix_hive.main, dolt_mode="server")
    monkeypatch.setattr(
        doctor.dolt_health,
        "probe_shared_server",
        lambda **k: doctor.dolt_health.ProbeResult(False, "127.0.0.1:3308 refused"),
    )

    data = doctor._data_store_engine(_cfg_one_hive("mr"))

    assert data["reachable"] is False
    assert "refused" in data["detail"]


def test_data_store_engine_reports_engine_metadata_mismatch(
    prefix_hive, no_host_dolt_servers, monkeypatch
):
    """Newly-in-scope surfacing (bh-areg.1's review): metadata pins embedded but the shared
    server is actually active for this run — bd's own main.go warns about exactly this."""
    _write_dolt_metadata(prefix_hive.main, dolt_mode="embedded")
    monkeypatch.setenv("BEADS_DOLT_SHARED_SERVER", "1")

    data = doctor._data_store_engine(_cfg_one_hive("mr"))

    assert data["relevant"] is True
    assert data["server_mode_hives"] == []  # persisted mode is still "embedded"
    assert len(data["mismatches"]) == 1
    assert data["mismatches"][0]["prefix"] == "mr"
    assert "embedded" in data["mismatches"][0]["reason"]


def test_render_store_engine_silent_when_not_relevant(capsys):
    doctor._render_store_engine({"relevant": False})
    assert capsys.readouterr().out == ""


def test_render_store_engine_shows_reachable(capsys):
    doctor._render_store_engine(
        {
            "relevant": True,
            "endpoint": {"host": "127.0.0.1", "port": 3308},
            "server_mode_hives": ["mr"],
            "reachable": True,
            "detail": "127.0.0.1:3308 reachable",
            "mismatches": [],
        }
    )
    out = capsys.readouterr().out
    assert "# Store Engine" in out
    assert "✓ reachable" in out
    assert "mr" in out


def test_render_store_engine_shows_unreachable_loudly_with_the_remedy(capsys):
    doctor._render_store_engine(
        {
            "relevant": True,
            "endpoint": {"host": "127.0.0.1", "port": 3308},
            "server_mode_hives": ["mr"],
            "reachable": False,
            "detail": "127.0.0.1:3308 refused the connection — nothing listening",
            "mismatches": [],
        }
    )
    out = capsys.readouterr().out
    assert "✗ UNREACHABLE" in out
    assert "bd dolt start" in out
    assert "does not auto-start" in out or "fall back to embedded" in out


def test_render_store_engine_shows_mismatch_warning(capsys):
    doctor._render_store_engine(
        {
            "relevant": True,
            "endpoint": {"host": "127.0.0.1", "port": 3308},
            "server_mode_hives": [],
            "reachable": None,
            "detail": None,
            "mismatches": [{"prefix": "mr", "reason": "shared-server mode is active but ..."}],
        }
    )
    out = capsys.readouterr().out
    assert "⚠ mr:" in out


def test_section_store_engine_renders_end_to_end(
    prefix_hive, no_host_dolt_servers, monkeypatch, capsys
):
    _write_dolt_metadata(prefix_hive.main, dolt_mode="server")
    monkeypatch.setattr(
        doctor.dolt_health,
        "probe_shared_server",
        lambda **k: doctor.dolt_health.ProbeResult(True, "127.0.0.1:3308 reachable"),
    )

    doctor._section_store_engine(_cfg_one_hive("mr"))

    out = capsys.readouterr().out
    assert "# Store Engine" in out
    assert "✓ reachable" in out


def test_section_mcp_available(capsys):
    """When fastmcp is importable, doctor reports it as available."""
    pytest.importorskip("fastmcp")
    doctor._section_mcp()
    out = capsys.readouterr().out
    assert "# MCP" in out
    assert "available" in out


def test_section_mcp_unavailable_shows_install_hint(monkeypatch, capsys):
    """When fastmcp is absent (broken install), doctor reports unavailable with a repair hint.

    The hint is PLANE-DERIVED since bh-jmw0, so the plane is pinned here rather than asserting a
    literal command: this used to assert `beadhive[otel]` unconditionally, which is the bug —
    that command is wrong on an editable checkout and inside the image."""
    monkeypatch.setitem(sys.modules, "fastmcp", None)
    monkeypatch.setattr(doctor.install_plane, "detect", lambda **k: doctor.install_plane.PYPI)

    doctor._section_mcp()

    out = capsys.readouterr().out
    assert "# MCP" in out
    assert "unavailable" in out
    assert "move off" in out
    assert "uv tool upgrade" not in out
    assert "ws[otel,mcp]" not in out


def test_section_observability_defaults(capsys):
    """Default config: log.format=auto, log.level=info, otel disabled."""
    cfg: dict = {}
    doctor._section_observability(cfg)
    out = capsys.readouterr().out
    assert "# Observability" in out
    assert "log.format: auto" in out
    assert "log.level: info" in out
    assert "otel.enabled: false" in out
    assert "endpoint: (not set)" in out


def test_section_observability_otel_enabled(capsys):
    """When otel is enabled and endpoint is set, both appear in output."""
    cfg = {"otel": {"enabled": True, "endpoint": "http://localhost:4317"}}
    doctor._section_observability(cfg)
    out = capsys.readouterr().out
    assert "otel.enabled: true" in out
    assert "http://localhost:4317" in out


def test_section_observability_otel_libs_absent(monkeypatch, capsys):
    """When the opentelemetry SDK is not installed, doctor shows unavailable + install hint."""
    monkeypatch.setattr(doctor.otel, "sdk_importable", lambda: False)
    cfg: dict = {}
    doctor._section_observability(cfg)
    out = capsys.readouterr().out
    assert "unavailable" in out
    assert "beadhive[otel]" in out


def test_section_observability_otel_libs_present(monkeypatch, capsys):
    """When the opentelemetry SDK is importable (api-only installs must NOT satisfy this —
    bh-vy4t9), doctor shows it as available."""
    monkeypatch.setattr(doctor.otel, "sdk_importable", lambda: True)
    cfg: dict = {}
    doctor._section_observability(cfg)
    out = capsys.readouterr().out
    assert "otel libs: available" in out


# ---- fleet health section ---------------------------------------------------


def _make_meta(
    *,
    category: Category,
    has_origin: bool = True,
    disk_bytes: int = 1000,
    dirty: bool = False,
    ahead: int = 0,
    age_days: float | None = 10.0,
    dolt_status: str = "absent",
) -> RepoMetadata:
    """Build a metadata-cache record with a single branch, as the Fleet Health rollup consumes it.

    Fleet Health now reads pre-measured ``metadata.RepoMetadata`` records (not ``safety.scan``), so
    tests feed records directly instead of monkeypatching the scan/age path.
    """
    return RepoMetadata(
        git_head="deadbeef",
        git_mtime=0.0,
        measured_at="2026-01-01T00:00:00Z",
        category=str(category),
        has_origin=has_origin,
        stash_count=0,
        disk_bytes=disk_bytes,
        commit_count=1,
        age_days=age_days,
        last_commit=None if age_days is None else "2026-01-01",
        branches=[
            {
                "name": "main",
                "ahead": ahead,
                "behind": 0,
                "has_upstream": has_origin,
                "dirty": dirty,
            }
        ],
        worktrees=[],
        dolt_ref={"status": dolt_status, "ahead": 0, "behind": 0},
    )


def test_section_fleet_health_empty(capsys):
    """With no repos, fleet health shows all zeros."""
    doctor._section_fleet_health({}, set())
    out = capsys.readouterr().out
    assert "# Fleet Health (0 repos scanned)" in out
    assert "dirty repos:          0" in out
    assert "unpushed branches:    0" in out
    assert "unpushed dolt state:  0" in out
    assert "no-origin repos:      0" in out
    assert "stale clones:         0" in out
    assert "reclaimable space:    0 B" in out


def test_section_fleet_health_counts(capsys):
    """Fleet health correctly counts dirty, unpushed, no-origin, and stale repos."""
    git_repos = {
        "github/org/dirty",
        "github/org/unpushed",
        "github/org/no-origin",
        "github/org/stale",
        "github/org/clean",
    }

    records = {
        "github/org/dirty": _make_meta(
            category=Category.WIP_DIRTY, has_origin=True, disk_bytes=1000, dirty=True
        ),
        "github/org/unpushed": _make_meta(
            category=Category.PUSH_NEEDED, has_origin=True, disk_bytes=2000, ahead=2
        ),
        "github/org/no-origin": _make_meta(
            category=Category.NO_ORIGIN_CLEAN, has_origin=False, disk_bytes=3000
        ),
        "github/org/stale": _make_meta(
            category=Category.READY, has_origin=True, disk_bytes=4000, age_days=400.0
        ),  # > MATURITY_STALE_DAYS (365)
        "github/org/clean": _make_meta(category=Category.READY, has_origin=True, disk_bytes=500),
    }

    # Act
    doctor._section_fleet_health(records, git_repos)
    out = capsys.readouterr().out

    # Assert counts
    assert "# Fleet Health (5 repos scanned)" in out
    assert "dirty repos:          1" in out
    assert "unpushed branches:    1" in out
    assert "unpushed dolt state:  0" in out
    assert "no-origin repos:      1" in out
    assert "stale clones:         1" in out
    # reclaimable = no-origin (3000) + stale (4000) = 7000 bytes = 6.8 KB
    assert "reclaimable space:    6.8 KB" in out
    assert "no-origin or stale" in out


def test_section_fleet_health_dolt_unpushed_counted_distinctly_from_git_unpushed(capsys):
    """A repo with clean git branches but unpushed Dolt state (refs/dolt/data) counts toward
    dolt-unpushed WITHOUT counting toward git-unpushed — the two tallies are independent
    (bh-59q1.1: a hive can read SAFE on git alone while its Beads state is unbacked)."""
    git_repos = {"github/org/dolt-ahead", "github/org/dolt-no-remote", "github/org/clean"}

    records = {
        "github/org/dolt-ahead": _make_meta(
            category=Category.READY, has_origin=True, dolt_status="ahead"
        ),
        "github/org/dolt-no-remote": _make_meta(
            category=Category.READY, has_origin=True, dolt_status="no-remote"
        ),
        "github/org/clean": _make_meta(
            category=Category.READY, has_origin=True, dolt_status="clean"
        ),
    }

    doctor._section_fleet_health(records, git_repos)
    out = capsys.readouterr().out

    assert "# Fleet Health (3 repos scanned)" in out
    assert "unpushed branches:    0" in out
    assert "unpushed dolt state:  2" in out


def test_section_fleet_health_counts_embedded_dolt_engine_unknown_status(capsys):
    """A dolt_ref status of 'unknown' (genuinely unverifiable, see safety.DoltRefInfo.reason)
    counts in its own 'unknown state' bucket — neither silently treated as clean nor
    rendered as confirmed unpushed."""
    git_repos = {"github/org/dolt-unknown", "github/org/clean"}

    records = {
        "github/org/dolt-unknown": _make_meta(
            category=Category.READY, has_origin=True, dolt_status="unknown"
        ),
        "github/org/clean": _make_meta(
            category=Category.READY, has_origin=True, dolt_status="clean"
        ),
    }

    doctor._section_fleet_health(records, git_repos)
    out = capsys.readouterr().out

    assert "# Fleet Health (2 repos scanned)" in out
    assert "unpushed dolt state:  0" in out
    assert "unknown state:        1" in out


def test_section_fleet_health_reclaimable_no_double_count(capsys):
    """A repo that is both no-origin and stale is counted in disk space only once."""
    git_repos = {"github/org/old-no-origin"}
    records = {
        "github/org/old-no-origin": _make_meta(
            category=Category.NO_ORIGIN_CLEAN, has_origin=False, disk_bytes=5000, age_days=400.0
        )
    }

    doctor._section_fleet_health(records, git_repos)
    out = capsys.readouterr().out

    assert "no-origin repos:      1" in out
    assert "stale clones:         1" in out
    # 5000 bytes counted once: 5000 / 1024 = 4.9 KB
    assert "reclaimable space:    4.9 KB" in out


def test_section_fleet_health_no_commits_is_stale(capsys):
    """A no-commit repo (cache age_days=None ⇒ inf) counts as stale, matching the prior inf>=365."""
    git_repos = {"github/org/empty"}
    records = {
        "github/org/empty": _make_meta(
            category=Category.NO_ORIGIN_EMPTY, has_origin=False, disk_bytes=2048, age_days=None
        )
    }

    doctor._section_fleet_health(records, git_repos)
    out = capsys.readouterr().out

    assert "stale clones:         1" in out
    assert "no-origin repos:      1" in out


def test_section_fleet_health_counts_missing_record_as_unknown(capsys):
    """A repo key with no cache record (e.g. path vanished after scan) counts as unknown
    state instead of vanishing from the tally — unverifiable is never silently green."""
    git_repos = {"github/org/ghost"}  # no record supplied

    doctor._section_fleet_health({}, git_repos)
    out = capsys.readouterr().out

    assert "# Fleet Health (1 repos scanned)" in out
    assert "dirty repos:          0" in out
    assert "unknown state:        1" in out


def test_section_fleet_health_stale_threshold_in_output(capsys):
    """The stale threshold (MATURITY_STALE_DAYS) appears in the stale-clones row."""
    doctor._section_fleet_health({}, set())
    out = capsys.readouterr().out

    stale_days = f"{safety.MATURITY_STALE_DAYS:.0f}d"
    assert stale_days in out


# ---- worktree disk measurement ---------------------------------------------


def test_read_mount_table_decodes_mountinfo_escapes(tmp_path):
    mountinfo = tmp_path / "mountinfo"
    mountinfo.write_text(
        "36 25 0:99 / /tmp/worktree\\040cache rw,nosuid,nodev - tmpfs tmpfs rw,size=123\n"
    )

    assert doctor._read_mount_table(mountinfo) == [
        {
            "mount_point": "/tmp/worktree cache",
            "device_id": "0:99",
            "filesystem_type": "tmpfs",
            "device": "tmpfs",
        }
    ]


def test_data_worktree_disk_usage_measures_only_managed_worktrees(monkeypatch, tmp_path):
    """Worktree bytes and each filesystem's free capacity are reported separately."""
    first = tmp_path / "first"
    second = tmp_path / "second"
    monkeypatch.setattr(
        doctor.worktree,
        "managed",
        lambda _cfg: [("one", str(first), "wt/one"), ("one", str(second), "wt/two")],
    )
    monkeypatch.setattr(
        doctor.safety,
        "_measure_disk_usage",
        lambda path: {str(first): 11, str(second): 29}[path],
    )
    monkeypatch.setattr(doctor.config, "worktrees_root", lambda _cfg: tmp_path)
    monkeypatch.setattr(
        doctor.shutil,
        "disk_usage",
        lambda path: SimpleNamespace(free=97 if Path(path) == tmp_path else 71),
    )
    monkeypatch.setattr(
        doctor,
        "_read_mount_table",
        lambda: [
            {
                "mount_point": "/",
                "device_id": "8:1",
                "filesystem_type": "ext4",
                "device": "/dev/vda1",
            },
            {
                "mount_point": str(tmp_path),
                "device_id": "0:41",
                "filesystem_type": "tmpfs",
                "device": "tmpfs",
            },
        ],
    )

    data = doctor._data_worktree_disk_usage(
        {
            "managed_repos": [
                {"prefix": "one"},
                {"prefix": "two"},
            ]
        }
    )

    assert data["hives"] == [
        {"prefix": "one", "worktree_bytes": 40, "worktree_count": 2},
        {"prefix": "two", "worktree_bytes": 0, "worktree_count": 0},
    ]
    assert data["total_worktree_bytes"] == 40
    assert data["disk_free_bytes"] == 97  # compatibility alias remains the worktree root
    assert data["worktree_filesystem"] == {
        "root": str(tmp_path),
        "measured_path": str(tmp_path),
        "mount_point": str(tmp_path),
        "filesystem_type": "tmpfs",
        "device": "tmpfs",
        "device_id": "0:41",
        "free_bytes": 97,
    }
    assert data["host_root_filesystem"] == {
        "root": "/",
        "measured_path": "/",
        "mount_point": "/",
        "filesystem_type": "ext4",
        "device": "/dev/vda1",
        "device_id": "8:1",
        "free_bytes": 71,
    }


def test_worktree_disk_usage_groups_count_and_size_per_filesystem(monkeypatch, tmp_path, capsys):
    """bh-qbu9t: doctor reports live worktree count and size per mounted filesystem."""
    ram = tmp_path / "ram"
    disk = tmp_path / "disk"
    paths = [ram / "a", ram / "b", disk / "c"]
    monkeypatch.setattr(
        doctor.worktree, "managed", lambda _cfg: [("one", str(p), "wt/x") for p in paths]
    )
    monkeypatch.setattr(doctor.safety, "_measure_disk_usage", lambda path: 10)
    monkeypatch.setattr(doctor.config, "worktrees_root", lambda _cfg: tmp_path)
    monkeypatch.setattr(doctor.shutil, "disk_usage", lambda _p: SimpleNamespace(free=1))
    mounts = [
        {"mount_point": "/", "device_id": "8:1", "filesystem_type": "ext4", "device": "/dev/a"},
        {
            "mount_point": str(ram),
            "device_id": "0:4",
            "filesystem_type": "tmpfs",
            "device": "tmpfs",
        },
    ]
    monkeypatch.setattr(doctor, "_read_mount_table", lambda: mounts)

    data = doctor._data_worktree_disk_usage({"managed_repos": [{"prefix": "one"}]})

    assert data["total_worktree_count"] == 3
    assert data["max_live"] == 64
    by_mount = {row["mount_point"]: row for row in data["filesystems"]}
    assert by_mount[str(ram)]["worktree_count"] == 2 and by_mount[str(ram)]["worktree_bytes"] == 20
    assert by_mount[str(ram)]["filesystem_type"] == "tmpfs"
    assert by_mount["/"]["worktree_count"] == 1 and by_mount["/"]["worktree_bytes"] == 10

    doctor._render_worktree_disk_usage(data)
    out = capsys.readouterr().out
    assert "3 live (cap 64)" in out and "tmpfs" in out and "2 worktree(s)" in out


def test_filesystem_capacity_uses_existing_parent_for_persistent_root(monkeypatch, tmp_path):
    """An absent persistent root is measured on its nearest existing parent filesystem."""
    root = tmp_path / "persistent-worktrees"
    calls = []

    def disk_usage(path):
        path = Path(path)
        calls.append(path)
        if path == root:
            raise FileNotFoundError(path)
        return SimpleNamespace(free=123)

    monkeypatch.setattr(doctor.shutil, "disk_usage", disk_usage)
    monkeypatch.setattr(
        doctor,
        "_filesystem_identity",
        lambda path: {
            "mount_point": str(tmp_path),
            "filesystem_type": "ext4",
            "device": "/dev/vdb1",
            "device_id": "8:17",
        },
    )

    data = doctor._filesystem_capacity(root)

    assert data == {
        "root": str(root),
        "measured_path": str(tmp_path),
        "mount_point": str(tmp_path),
        "filesystem_type": "ext4",
        "device": "/dev/vdb1",
        "device_id": "8:17",
        "free_bytes": 123,
    }
    assert calls == [root, tmp_path]


# ---- doctor_payload structured dict -----------------------------------------

# The version envelope every machine payload carries (bh-0olv9.2, `beadhive.jsonout`), named
# apart from the sections because it is a property of the CONTRACT, not a diagnostics section.
_ENVELOPE = {"schema_version", "command"}

# The section keys beadhive://doctor exposes; asserted here and in the MCP resource test.
_DOCTOR_SECTIONS = {
    "config",
    "hq_route",
    "providers",
    "orgs",
    "hives",
    "inventory",
    "disk_usage",
    "worktree_disk_usage",
    "ram_backed",
    "fleet_health",
    "worktrees",
    "molecules",
    "prefix_mismatches",
    "hq_remotes",
    "node_id",
    "beads_role",
    "beads_routing",
    "unpublished",
    "state_unpublished",
    "remote_behind",
    "stores",
    "store_engine",
    "dispatch",
    "host_daemon",
    "group_auth",
    "authority_expiry",
    "trust_profile",
    "write_policy",
    "mcp",
    "harness_plugin",
    "seats",
    "intake_holds",
    "intake_reports",
    "install",
    "observability",
    "build_verify",
    "tracker_adapters",
    "link_coverage",
    "writer_fence",
    "forward",
    "validation_routing",
    "validation_broker",
    "run_store_index",
    "warnings",
    "timings",
    "skipped_sections",
}


def test_host_daemon_is_a_separate_structured_doctor_section(monkeypatch, capsys):
    payload = {
        "state": "listener-unreachable",
        "healthy": False,
        "supervisor": {
            "backend": "recording",
            "detail": "installed but stopped",
            "supported": True,
            "capability": "manage",
            "handoff": None,
        },
        "readiness": {"state": "unavailable", "detail": "connection refused"},
        "guidance": {
            "start": "bh host daemon start",
            "status": "bh host daemon status",
            "logs": "read daemon logs",
            "control": "verified control record: /tmp/control.json",
        },
    }
    monkeypatch.setattr(daemon_supervisor, "configured", lambda cfg: True)
    monkeypatch.setattr(
        daemon_supervisor,
        "daemon_service_status",
        lambda: SimpleNamespace(payload=lambda: payload),
    )

    data = doctor._data_host_daemon({})
    doctor._render_host_daemon(data)
    out = capsys.readouterr().out

    assert data["configured"] is True
    assert data["state"] == "listener-unreachable"
    assert "# Host Daemon" in out
    assert "connection refused" in out
    assert "bh host daemon start" in out
    assert "/tmp/control.json" in out


def test_host_daemon_doctor_reports_detect_only_handoff_without_claiming_start(capsys):
    data = {
        "configured": True,
        "state": "stopped",
        "healthy": False,
        "supervisor": {
            "backend": "systemd-user",
            "detail": "unit not installed",
            "supported": False,
            "capability": "detect-only",
            "handoff": "platform lifecycle management is owned by bh-q0lol.14",
        },
        "readiness": {"state": "unavailable", "detail": "daemon is stopped"},
        "guidance": {
            "start": "must not be rendered",
            "status": "systemctl --user status unit",
            "logs": "journalctl --user -u unit",
            "control": "verified control record",
        },
    }

    doctor._render_host_daemon(data)
    out = capsys.readouterr().out

    assert "detect-only" in out
    assert "bh-q0lol.14" in out
    assert "must not be rendered" not in out


def test_host_daemon_doctor_section_is_explicit_when_not_configured(monkeypatch):
    monkeypatch.setattr(daemon_supervisor, "configured", lambda cfg: False)
    assert doctor._data_host_daemon({}) == {
        "configured": False,
        "state": "not-configured",
        "healthy": False,
        "detail": "host.daemon.enabled=false",
    }


def test_doctor_payload_has_all_section_keys(hive, fakebd):  # noqa: F811
    """doctor_payload() returns a structured dict keyed by every diagnostics section. The two HQ
    sections are there only when an HQ is configured (bh-73dtoo)."""
    payload = doctor.doctor_payload()
    assert set(payload.keys()) == (_DOCTOR_SECTIONS - _HQ_SECTIONS) | _ENVELOPE


_HQ_SECTIONS = {"hq_route", "trust_profile"}


def test_doctor_payload_keeps_the_hq_sections_for_a_configured_hq(
    hive,  # noqa: F811
    fakebd,  # noqa: F811
    monkeypatch,
):
    monkeypatch.setenv("BH_HQ_ROUTE", "sql")  # an explicit route configures an HQ

    assert set(doctor.doctor_payload().keys()) == _DOCTOR_SECTIONS | _ENVELOPE


@pytest.mark.parametrize(
    "env", [{}, {"BH_HQ_AUTHORITY_ENFORCE": "false"}, {"BH_HQ_AUTHORITY_MODE": "trusted"}]
)
def test_a_registered_local_hq_keeps_its_trust_profile_without_route_advice(monkeypatch, env):
    """A switched-off authority check is shown, and a purely local HQ is not told to move to an
    HQ service (bh-73dtoo)."""
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    cfg = {"managed_repos": [{"provider": "local", "org": "factory", "repo": "hq", "kind": "hq"}]}

    profile = doctor._data_trust_profile(cfg)

    assert profile is not None and profile["line"]
    assert doctor._data_hq_route() is None


def test_doctor_payload_sections_are_structured(hive, fakebd):  # noqa: F811
    """Section fragments carry structured shapes, not rendered strings."""
    payload = doctor.doctor_payload()
    assert payload["config"]["git_workspace"]["enabled"] in (True, False)
    assert isinstance(payload["providers"], list)
    assert isinstance(payload["inventory"]["git_repos_on_disk"], int)
    assert set(payload["worktree_disk_usage"]) == {
        "hives",
        "total_worktree_bytes",
        "disk_free_bytes",
        "worktree_filesystem",
        "host_root_filesystem",
        "total_worktree_count",
        "filesystems",
        "max_live",
    }
    assert set(payload["fleet_health"]) >= {
        "repos_scanned",
        "dirty",
        "unknown",
        "reclaimable_bytes",
    }
    assert isinstance(payload["warnings"], list)


# ---- _data_mcp new keys (doctor-keys) -------------------


def test_data_mcp_extra_present(monkeypatch):
    """_data_mcp returns mcp_extra=True when fastmcp is importable."""
    import types

    monkeypatch.setitem(sys.modules, "fastmcp", types.ModuleType("fastmcp"))
    monkeypatch.setattr(doctor, "_plugin_declares_server", lambda cfg: False)
    d = doctor._data_mcp({})
    assert d["mcp_extra"] is True
    assert d["fastmcp_available"] is True  # backward-compat alias


def test_data_mcp_extra_absent(monkeypatch):
    """_data_mcp returns mcp_extra=False when fastmcp is not installed."""
    monkeypatch.setitem(sys.modules, "fastmcp", None)
    monkeypatch.setattr(doctor, "_plugin_declares_server", lambda cfg: False)
    d = doctor._data_mcp({})
    assert d["mcp_extra"] is False
    assert d["fastmcp_available"] is False  # backward-compat alias


def test_data_mcp_plugin_declares_server_true(monkeypatch):
    """_data_mcp returns plugin_declares_server=True when the .mcp.json exists."""
    monkeypatch.setattr(doctor, "_plugin_declares_server", lambda cfg: True)
    d = doctor._data_mcp({})
    assert d["plugin_declares_server"] is True


def test_data_mcp_plugin_declares_server_false(monkeypatch):
    """_data_mcp returns plugin_declares_server=False when .mcp.json is absent."""
    monkeypatch.setattr(doctor, "_plugin_declares_server", lambda cfg: False)
    d = doctor._data_mcp({})
    assert d["plugin_declares_server"] is False


def test_render_mcp_extra_absent_shows_hint(monkeypatch, capsys):
    """When mcp_extra=False, render shows unavailable + bundled-server silent-fail hint.

    Plane pinned rather than asserting a literal command (bh-jmw0) — see the note on
    `test_section_mcp_unavailable_shows_install_hint`."""
    monkeypatch.setattr(
        doctor.install_plane, "detect", lambda **k: doctor.install_plane.PROVISIONED
    )
    d = {"mcp_extra": False, "plugin_declares_server": True, "fastmcp_available": False}

    doctor._render_mcp(d)

    out = capsys.readouterr().out
    assert "# MCP" in out
    assert "unavailable" in out
    assert "beadhive[otel]" in out
    assert "nix profile upgrade --all" in out  # the toolchain half, on a provisioned host
    assert "ws[otel,mcp]" not in out
    assert "silently fail" in out


def test_render_mcp_both_healthy(monkeypatch, capsys):
    """When mcp_extra=True and plugin_declares_server=True, render shows both healthy."""
    d = {"mcp_extra": True, "plugin_declares_server": True, "fastmcp_available": True}
    doctor._render_mcp(d)
    out = capsys.readouterr().out
    assert "fastmcp: available" in out
    assert "plugin declares server: yes" in out


def test_plugin_declares_server_reads_mcp_json(tmp_path, monkeypatch):
    """_plugin_declares_server returns True when .mcp.json declares mcpServers.bh."""
    import json as _json

    monkeypatch.delenv("BH_PLUGIN_DIR", raising=False)  # exercise the marketplace-root path
    manifest = tmp_path / ".claude-plugin" / "marketplace.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_text(_json.dumps({"plugins": [{"name": "bh", "source": "./bh"}]}))
    mcp_path = tmp_path / "bh" / ".mcp.json"
    mcp_path.parent.mkdir(parents=True)
    mcp_path.write_text(_json.dumps({"mcpServers": {"bh": {"command": "bh-mcp", "args": []}}}))
    monkeypatch_cfg = {"managed_repos": []}  # force fallback to package anchor
    # Patch _marketplace_root to return our tmp_path
    import beadhive.config as cfg_mod

    original = cfg_mod._marketplace_root
    cfg_mod._marketplace_root = lambda cfg, plugin: tmp_path
    try:
        result = doctor._plugin_declares_server(monkeypatch_cfg)
    finally:
        cfg_mod._marketplace_root = original
    assert result is True


def test_plugin_declares_server_false_when_absent(tmp_path, monkeypatch):
    """_plugin_declares_server returns False when no .mcp.json exists at the root."""
    import beadhive.config as cfg_mod

    monkeypatch.delenv("BH_PLUGIN_DIR", raising=False)
    original = cfg_mod._marketplace_root
    cfg_mod._marketplace_root = lambda cfg, plugin: tmp_path
    try:
        result = doctor._plugin_declares_server({})
    finally:
        cfg_mod._marketplace_root = original
    assert result is False


# ---- group_auth section (bh-4y0r.3) ------------------------------------------


@pytest.fixture
def global_gitconfig(tmp_path, monkeypatch):
    cfg_file = tmp_path / "gitconfig-global"
    cfg_file.write_text("")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(cfg_file))
    return cfg_file


def test_data_group_auth_reports_rows_and_warnings(tmp_path, monkeypatch, global_gitconfig):
    monkeypatch.setenv("GIT_WORKSPACE", str(tmp_path))
    (tmp_path / "workspace.toml").write_text(
        '[[provider]]\nprovider = "github"\nname = "acme"\npath = "github"\n'
    )
    data = doctor._data_group_auth({})
    assert data["groups"][0]["path"] == "github"
    assert any("no scoped identity" in w for w in data["warnings"])


def test_render_group_auth_smoke(capsys):
    d = {
        "groups": [
            {
                "path": "github",
                "account": "acme",
                "name": "",
                "email": "",
                "signingkey": "",
                "scoped": False,
                "insteadof_alias": None,
            }
        ],
        "warnings": [
            "repo group 'github' has no scoped identity (no includeIf gitdir: block) "
            "— falling back to the global user.name/email"
        ],
    }
    doctor._render_group_auth(d)
    out = capsys.readouterr().out
    assert "Repo-group auth" in out
    assert "github/acme" in out
    assert "no scoped identity" in out


def test_collect_group_auth_empty_when_no_repo_groups(hive, fakebd):  # noqa: F811
    """bh-hsus.4: git-workspace has no `enabled` flag to gate `_data_group_auth` on any more
    (it's always called) — this hermetic env just has no workspace*.toml, so `groups(cfg)` is
    empty and the section comes back empty on its own."""
    payload = doctor.doctor_payload()
    assert payload["group_auth"] == {"groups": [], "warnings": []}


# ---- Harness section (bh-tx2hp) ------------------------------------------------
# "No role skill exists without the plugin" — durable/re-checked twin of `bh host provision`'s
# own `harness plugin` step: silent unless this host's OWN registered role implies it runs a
# seat (executor/transient); a viewer or an unregistered host reports nothing here.


def test_this_host_role_none_without_a_host_identity(monkeypatch):
    def boom():
        raise FileNotFoundError("no host.yaml")

    monkeypatch.setattr(doctor.host, "host_id", boom)
    assert doctor._this_host_role({}) is None


def test_this_host_role_none_without_a_local_hq(monkeypatch, tmp_path):
    monkeypatch.setattr(doctor.host, "host_id", lambda: "h1")
    monkeypatch.setattr(doctor.config, "hq_dir", lambda: tmp_path / "hq")  # no `.beads` yet
    assert doctor._this_host_role({}) is None


def test_this_host_role_none_when_unregistered(monkeypatch, tmp_path):
    hq_dir = tmp_path / "hq"
    (hq_dir / ".beads").mkdir(parents=True)
    monkeypatch.setattr(doctor.host, "host_id", lambda: "h1")
    monkeypatch.setattr(doctor.config, "hq_dir", lambda: hq_dir)

    def missing(*_a):
        raise FileNotFoundError("no manifest")

    monkeypatch.setattr(doctor.hosts, "load", missing)
    assert doctor._this_host_role({}) is None


def test_this_host_role_reads_the_manifest(monkeypatch, tmp_path):
    hq_dir = tmp_path / "hq"
    (hq_dir / ".beads").mkdir(parents=True)
    monkeypatch.setattr(doctor.host, "host_id", lambda: "h1")
    monkeypatch.setattr(doctor.config, "hq_dir", lambda: hq_dir)
    monkeypatch.setattr(doctor.hosts, "load", lambda *_a: SimpleNamespace(role="executor"))
    assert doctor._this_host_role({}) == "executor"


def test_data_harness_plugin_none_for_a_role_that_never_runs_a_seat(monkeypatch):
    monkeypatch.setattr(doctor, "_this_host_role", lambda cfg: "viewer")
    assert doctor._data_harness_plugin({}) is None


def test_data_harness_plugin_none_when_role_unresolvable(monkeypatch):
    monkeypatch.setattr(doctor, "_this_host_role", lambda cfg: None)
    assert doctor._data_harness_plugin({}) is None


def test_data_harness_plugin_reports_missing_claude_cli(monkeypatch):
    monkeypatch.setattr(doctor, "_this_host_role", lambda cfg: "executor")
    monkeypatch.setattr(doctor.shutil, "which", lambda _cmd: None)
    d = doctor._data_harness_plugin({})
    assert d["installed"] is False
    assert "no `claude` CLI" in d["detail"]


def test_data_harness_plugin_reports_installed(monkeypatch):
    monkeypatch.setattr(doctor, "_this_host_role", lambda cfg: "transient")
    monkeypatch.setattr(doctor.shutil, "which", lambda _cmd: "/usr/bin/claude")
    monkeypatch.setattr(doctor.hive, "_is_plugin_installed", lambda _plugin: True)
    d = doctor._data_harness_plugin({})
    assert d == {
        "role": "transient",
        "plugin": "bh",
        "installed": True,
        "detail": "'bh' installed",
    }


def test_data_harness_plugin_reports_missing_plugin_with_the_install_command(monkeypatch):
    monkeypatch.setattr(doctor, "_this_host_role", lambda cfg: "executor")
    monkeypatch.setattr(doctor.shutil, "which", lambda _cmd: "/usr/bin/claude")
    monkeypatch.setattr(doctor.hive, "_is_plugin_installed", lambda _plugin: False)
    d = doctor._data_harness_plugin({})
    assert d["installed"] is False
    assert "NOT installed" in d["detail"]
    assert "claude plugin install bh@beadhive" in d["detail"]


def test_render_harness_plugin_silent_when_none(capsys):
    doctor._render_harness_plugin(None)
    assert capsys.readouterr().out == ""


def test_render_harness_plugin_shows_role_and_state(capsys):
    doctor._render_harness_plugin(
        {"role": "executor", "plugin": "bh", "installed": False, "detail": "'bh' NOT installed"}
    )
    out = capsys.readouterr().out
    assert "# Harness (role=executor)" in out
    assert "✗" in out
    assert "NOT installed" in out


# ---- seats section (bh-og0q.4) -----------------------------------------------
# "Which seats can this host run" rides hitch_plugin's Plugin.readiness hook — the acceptance
# bar is total silence (no header, no line) when hitch is disabled/absent, and a per-seat
# breakdown (hard blocker vs reduced capability vs runnable) when it's enabled.


def test_data_seats_none_when_hitch_disabled():
    """Disabled (or entirely absent from config) is the default — _data_seats returns None."""
    assert doctor._data_seats({}) is None
    assert doctor._data_seats({"hitch": {"enabled": False}}) is None


def test_render_seats_silent_when_none(capsys):
    """No header, no line at all — stronger than `bh hive ready`'s own 'na' convention."""
    doctor._render_seats(None)
    assert capsys.readouterr().out == ""


def test_section_seats_silent_when_hitch_disabled(capsys):
    doctor._section_seats({})
    assert capsys.readouterr().out == ""


def test_data_seats_reads_the_plugin_readiness_hook(monkeypatch):
    """_data_seats rides hitch_plugin.PLUGIN — the SAME (state, detail) hook `bh hive ready`
    consumes — rather than a bespoke doctor-only capability check. Swaps the whole PLUGIN
    object (a frozen dataclass instance can't have one field patched in place) so `_data_seats`
    is provably going through `.enabled`/`.readiness`, not calling `hitch_plugin._readiness`
    directly. Uses `full=True` — the default (`full=False`, bh-gqfrm) skips the per-seat fanout
    entirely and is covered by `test_data_seats_default_skips_the_seat_fanout` below."""
    cfg = {"hitch": {"enabled": True}}
    fake_plugin = SimpleNamespace(
        enabled=lambda cfg, entry: True,
        readiness=lambda cfg, entry: ("warn", "dispatcher: cannot run — x"),
    )
    monkeypatch.setattr(hitch_plugin, "PLUGIN", fake_plugin)
    d = doctor._data_seats(cfg, full=True)
    assert d == {"state": "warn", "detail": "dispatcher: cannot run — x", "seats_checked": True}


def test_data_seats_default_skips_the_seat_fanout(monkeypatch):
    """bh-gqfrm: the default (`full=False`) call passes `full=False` through to the readiness
    hook rather than running the 7-way preflight fanout, and the fake's return value flows
    through unchanged."""
    cfg = {"hitch": {"enabled": True}}
    seen = {}

    def fake_readiness(cfg, entry, **kwargs):
        seen.update(kwargs)
        return ("ok", "hitch on PATH; repo /r; per-seat checks skipped by default")

    fake_plugin = SimpleNamespace(enabled=lambda cfg, entry: True, readiness=fake_readiness)
    monkeypatch.setattr(hitch_plugin, "PLUGIN", fake_plugin)
    d = doctor._data_seats(cfg)
    assert seen == {"full": False}
    assert d == {
        "state": "ok",
        "detail": "hitch on PATH; repo /r; per-seat checks skipped by default",
        "seats_checked": False,
    }


def test_data_seats_marks_seats_checked_true_under_full(monkeypatch):
    """bh-gqfrm review round 2: `seats_checked` is the machine-readable twin of `full` — a
    consumer branches on this field instead of string-matching `detail`'s prose. `--seats` (full)
    flips it to True; the default flips it to False (asserted above)."""
    cfg = {"hitch": {"enabled": True}}
    fake_plugin = SimpleNamespace(
        enabled=lambda cfg, entry: True,
        readiness=lambda cfg, entry, **kwargs: (
            "ok",
            "hitch on PATH; repo /r; seats -\n  x: runnable",
        ),
    )
    monkeypatch.setattr(hitch_plugin, "PLUGIN", fake_plugin)
    assert doctor._data_seats(cfg, full=True)["seats_checked"] is True
    assert doctor._data_seats(cfg, full=False)["seats_checked"] is False


def test_render_seats_shows_per_seat_breakdown(capsys):
    d = {
        "state": "warn",
        "detail": "hitch on PATH; repo /r; seats -\n  dispatcher: runnable\n  "
        "developer: cannot run — beadhive: required binary 'example-tool' not found in PATH",
    }
    doctor._render_seats(d)
    out = capsys.readouterr().out
    assert "# Seats (hitch)" in out
    assert "dispatcher: runnable" in out
    assert "developer: cannot run" in out
    assert "example-tool" in out


def test_doctor_render_includes_seats_section(monkeypatch, hive, fakebd, capsys):  # noqa: F811
    """End-to-end: `doctor()` calls `_render_seats` with the collected payload's `seats` key."""
    monkeypatch.setattr(
        doctor, "_data_seats", lambda cfg, **kwargs: {"state": "ok", "detail": "x: runnable"}
    )
    doctor.doctor()
    out = capsys.readouterr().out
    assert "# Seats (hitch)" in out
    assert "x: runnable" in out


# ---- install-staleness section (bh-9plr) ------------------------------------


def _write_pkg(pkg_dir, marker):
    """Materialize a minimal src/beadhive package with a marker line, return its dir."""
    pkg_dir.mkdir(parents=True, exist_ok=True)
    (pkg_dir / "__init__.py").write_text(f"# {marker}\n")
    return pkg_dir


def test_install_from_source_is_never_stale(tmp_path, monkeypatch):
    """When the running package IS the self-hive source dir, staleness is not flagged."""
    src = _write_pkg(tmp_path / "src" / "beadhive", "v1")
    monkeypatch.setattr(doctor, "_running_pkg_dir", lambda: src.resolve())
    monkeypatch.setattr(doctor, "_source_pkg_dir", lambda cfg: src.resolve())
    d = doctor._data_install({})
    assert d["from_source"] is True
    assert d["stale"] is False


def test_install_stale_when_snapshot_diverges(tmp_path, monkeypatch):
    """An installed snapshot whose .py differs from the self-hive source is flagged stale."""
    installed = _write_pkg(tmp_path / "installed" / "beadhive", "OLD")
    source = _write_pkg(tmp_path / "src" / "beadhive", "NEW")
    monkeypatch.setattr(doctor, "_running_pkg_dir", lambda: installed.resolve())
    monkeypatch.setattr(doctor, "_source_pkg_dir", lambda cfg: source.resolve())
    d = doctor._data_install({})
    assert d["from_source"] is False
    assert d["stale"] is True


def test_install_in_sync_not_stale(tmp_path, monkeypatch):
    """Identical .py content (a fresh install) hashes equal and is not stale."""
    installed = _write_pkg(tmp_path / "installed" / "beadhive", "SAME")
    source = _write_pkg(tmp_path / "src" / "beadhive", "SAME")
    monkeypatch.setattr(doctor, "_running_pkg_dir", lambda: installed.resolve())
    monkeypatch.setattr(doctor, "_source_pkg_dir", lambda cfg: source.resolve())
    d = doctor._data_install({})
    assert d["stale"] is False


def test_install_no_source_checkout_skips_check(tmp_path, monkeypatch):
    """With no self-hive source found, staleness cannot be judged and stays False."""
    installed = _write_pkg(tmp_path / "installed" / "beadhive", "x")
    monkeypatch.setattr(doctor, "_running_pkg_dir", lambda: installed.resolve())
    monkeypatch.setattr(doctor, "_source_pkg_dir", lambda cfg: None)
    d = doctor._data_install({})
    assert d["source_dir"] is None
    assert d["stale"] is False


def _no_host_probe(tmp_path, monkeypatch):
    """Keep `_section_install` off the real host: no ~/.nix-profile read, no tool probing."""
    from beadhive import install_plane, setup

    monkeypatch.setattr(install_plane, "_NIX_PROFILE_BIN", tmp_path / "absent-nix-profile" / "bin")
    monkeypatch.setattr(setup, "probe_tools", lambda: {})


def test_section_install_renders_stale_reinstall_command(tmp_path, monkeypatch, capsys):
    """The command is now PLANE-DERIVED (bh-jmw0), so this pins the shape rather than one literal:
    a stale snapshot still tells the operator how to repair it, via whichever plane it is on."""
    installed = _write_pkg(tmp_path / "installed" / "beadhive", "OLD")
    source = _write_pkg(tmp_path / "src" / "beadhive", "NEW")
    monkeypatch.setattr(doctor, "_running_pkg_dir", lambda: installed.resolve())
    monkeypatch.setattr(doctor, "_source_pkg_dir", lambda cfg: source.resolve())
    monkeypatch.setattr(doctor.install_plane, "detect", lambda **k: doctor.install_plane.PYPI)
    _no_host_probe(tmp_path, monkeypatch)

    doctor._section_install({})

    out = capsys.readouterr().out
    assert "# Install" in out
    assert "STALE" in out
    assert "move off:" in out


def test_section_install_pins_the_reinstall_to_the_source_version(tmp_path, monkeypatch, capsys):
    """A provisioned host must be told to reinstall AT A VERSION (bh-jmw0). The old hint was
    unpinned, so following it moved the host off the pin `install.sh` derived from the tag —
    undoing the mechanism release-pin.sh exists to make unforgeable."""
    installed = _write_pkg(tmp_path / "installed" / "beadhive", "OLD")
    source = _write_pkg(tmp_path / "hive" / "src" / "beadhive", "NEW")
    (source.parents[1] / "pyproject.toml").write_text('[project]\nversion = "9.9.9"\n')
    monkeypatch.setattr(doctor, "_running_pkg_dir", lambda: installed.resolve())
    monkeypatch.setattr(doctor, "_source_pkg_dir", lambda cfg: source.resolve())
    monkeypatch.setattr(
        doctor.install_plane, "detect", lambda **k: doctor.install_plane.PROVISIONED
    )

    doctor._section_install({})

    out = capsys.readouterr().out
    assert "beadhive[otel]==9.9.9" in out, f"unpinned reinstall would unpin the host: {out}"
    assert "nix profile upgrade --all" in out, "the toolchain half must not go unsaid"


def test_section_install_never_tells_a_container_to_reinstall(tmp_path, monkeypatch, capsys):
    """Inside the image bh comes from a wheel at BUILD time, so a reinstall is discarded by the
    next `docker compose up` — the bh-h5if disappearing act. Say rebuild, or say nothing."""
    installed = _write_pkg(tmp_path / "installed" / "beadhive", "OLD")
    source = _write_pkg(tmp_path / "src" / "beadhive", "NEW")
    monkeypatch.setattr(doctor, "_running_pkg_dir", lambda: installed.resolve())
    monkeypatch.setattr(doctor, "_source_pkg_dir", lambda cfg: source.resolve())
    monkeypatch.setattr(doctor.install_plane, "detect", lambda **k: doctor.install_plane.CONTAINER)

    doctor._section_install({})

    out = capsys.readouterr().out
    assert "uv tool install" not in out
    assert "rebuild the image" in out


def _adopted_release(tmp_path, version="0.54.5"):
    """A fake adopted BH_HOME (factory layout: `current -> releases/<v>`, sealed release, the
    package under its venv). Returns (home, running package dir)."""
    import json

    home = tmp_path / "beadhive"
    release = home / "releases" / version
    pkg = release / "lib" / "python3.12" / "site-packages" / "beadhive"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("OLD\n")
    (release / ".bh-release").write_text(json.dumps({"format": 1, "version": version}))
    (home / "current").symlink_to(f"releases/{version}")
    return home, pkg.resolve()


def test_section_install_on_an_adopted_host_says_stage_switch_confirm(
    tmp_path, monkeypatch, capsys
):
    """bh-h530od: on a host whose bh runs from the release pointer, `uv tool upgrade` upgrades a
    uv env nothing runs. Detection here is REAL, against a fixture BH_HOME — only the container
    marker, the editable tell and the frame probe are pinned."""
    from beadhive import install_plane

    _home, running = _adopted_release(tmp_path)
    source = _write_pkg(tmp_path / "hive" / "src" / "beadhive", "NEW")
    (source.parents[1] / "pyproject.toml").write_text('[project]\nversion = "0.55.0"\n')
    monkeypatch.delenv("BH_IN_CONTAINER", raising=False)
    monkeypatch.setattr(install_plane, "_is_editable", lambda package_dir=None: False)
    monkeypatch.setattr(install_plane, "_frame_enrolled", lambda: False)
    monkeypatch.setattr(doctor, "_running_pkg_dir", lambda: running)
    monkeypatch.setattr(doctor, "_source_pkg_dir", lambda cfg: source.resolve())
    _no_host_probe(tmp_path, monkeypatch)
    # The legacy line detects from the real package dir; an adopted host's reads as none.
    monkeypatch.setattr(doctor, "_legacy_plane", lambda: None)

    doctor._section_install({})

    out = capsys.readouterr().out
    assert "STALE" in out
    assert "bh host runtime stage 0.55.0" in out
    assert "bh host runtime switch 0.55.0" in out
    assert "bh host runtime confirm" in out
    assert "bh host runtime rollback" in out
    assert "uv tool" not in out


def test_section_install_on_an_adopted_frame_names_the_rollout_path(tmp_path, monkeypatch, capsys):
    from beadhive import install_plane

    home, running = _adopted_release(tmp_path)
    source = _write_pkg(tmp_path / "hive" / "src" / "beadhive", "NEW")
    (source.parents[1] / "pyproject.toml").write_text('[project]\nversion = "0.55.0"\n')
    monkeypatch.delenv("BH_IN_CONTAINER", raising=False)
    monkeypatch.setattr(install_plane, "_is_editable", lambda package_dir=None: False)
    monkeypatch.setattr(install_plane, "_frame_enrolled", lambda: True)
    monkeypatch.setattr(doctor, "_running_pkg_dir", lambda: running)
    monkeypatch.setattr(doctor, "_source_pkg_dir", lambda cfg: source.resolve())
    _no_host_probe(tmp_path, monkeypatch)
    # The legacy line detects from the real package dir; an adopted host's reads as none.
    monkeypatch.setattr(doctor, "_legacy_plane", lambda: None)

    doctor._section_install({})

    out = capsys.readouterr().out
    assert f"{home.resolve()}/launcher/bh-host-launch switch 0.55.0 --rollout" in out
    assert "adopt-release-pointer.md 8.3" in out
    assert "uv tool" not in out


def test_render_mcp_on_the_release_pointer_gives_its_repair(monkeypatch, capsys):
    """The MCP section's broken-install repair goes through the same seam (bh-jmw0)."""
    monkeypatch.setattr(
        doctor.install_plane, "detect", lambda **k: doctor.install_plane.RELEASE_POINTER
    )
    monkeypatch.setattr(doctor.install_plane, "_frame_enrolled", lambda: False)
    d = {"mcp_extra": False, "plugin_declares_server": False, "fastmcp_available": False}

    doctor._render_mcp(d)

    out = capsys.readouterr().out
    assert "bh host runtime stage <version>" in out
    assert "uv tool" not in out


def test_legacy_plane_advice_stays_silent_on_the_release_pointer(monkeypatch):
    """Posture-2 advice is PYPI-only; an adopted host is managed and must not be told otherwise."""
    monkeypatch.setattr(
        doctor.install_plane, "detect", lambda **k: doctor.install_plane.RELEASE_POINTER
    )

    assert doctor._legacy_plane() is None


# ---- furnish drift (declared zero-footprint vs tracked .beads) ---------------


def _furnish_drift_repo(tmp_path, *, track_beads: bool):
    root = tmp_path / "ws"
    repo = root / "github" / "acme" / "zf"
    repo.mkdir(parents=True)
    _git("init", "-q", "-b", "main", cwd=repo)
    _git("config", "user.email", "t@ws.dev", cwd=repo)
    _git("config", "user.name", "T", cwd=repo)
    (repo / ".beads").mkdir()
    (repo / ".beads" / "config.yaml").write_text("prefix: zf\n")
    if track_beads:
        _git("add", ".beads", cwd=repo)
        _git("commit", "-q", "-m", "scaffold", cwd=repo)
    return root


def _furnish_warns(root, entry):
    return doctor._data_warnings({}, root, [entry], set(), set(), set(), set())


def test_data_warnings_skips_hq_and_declared_remote_only_hives(monkeypatch, tmp_path):
    manifest = hosts.HostManifest(
        host_id="this-host",
        label="fixture-host",
        os="linux",
        arch="x86_64",
        role="executor",
        identity=hosts.IdentityMechanism(kind="none", value=""),
        remote_only_hives=["hl"],
    )
    monkeypatch.setattr(doctor, "_this_host_manifest", lambda: manifest)
    entries = [
        {"provider": "github", "org": "acme", "repo": "homelab", "prefix": "hl"},
        {"provider": "local", "org": "factory", "repo": "hq", "prefix": "hq", "kind": "hq"},
    ]

    warns = doctor._data_warnings({}, tmp_path, entries, set(), set(), set(), set())

    assert not any("has no local checkout" in warning for warning in warns)


def test_data_warnings_diagnoses_bad_remote_only_hive_prefixes(monkeypatch, tmp_path):
    manifest = hosts.HostManifest(
        host_id="this-host",
        label="fixture-host",
        os="linux",
        arch="x86_64",
        role="executor",
        identity=hosts.IdentityMechanism(kind="none", value=""),
        remote_only_hives=["hl", "hl", "missing"],
    )
    monkeypatch.setattr(doctor, "_this_host_manifest", lambda: manifest)
    entries = [{"provider": "github", "org": "acme", "repo": "homelab", "prefix": "hl"}]

    warns = doctor._data_warnings({}, tmp_path, entries, set(), set(), set(), set())

    assert "host manifest remote_only_hives repeats hive prefix: hl" in warns
    assert "host manifest remote_only_hives has unknown hive prefix: missing" in warns


def test_doctor_reports_resolved_disabled_attest_key():
    cfg = {
        "work": {
            "attest": {
                "keys": [
                    {
                        "name": "stateful",
                        "cmd": "just stateful",
                        "enabled": False,
                        "disabled_reason": "host capacity incident bh-example",
                        "disabled_until": "2999-01-01T00:00:00Z",
                    }
                ]
            }
        }
    }
    entry = {"prefix": "bh"}

    warns = doctor._disabled_attest_key_warnings(cfg, [entry])

    assert len(warns) == 1
    assert "hive 'bh'" in warns[0]
    assert "stateful" in warns[0] and "DISABLED" in warns[0]
    assert "host capacity incident" in warns[0]


def test_doctor_reports_expired_disable_as_fail_closed():
    cfg = {
        "work": {
            "attest": {
                "keys": [
                    {
                        "name": "stateful",
                        "cmd": "just stateful",
                        "enabled": False,
                        "disabled_reason": "past maintenance",
                        "disabled_until": "2000-01-01T00:00:00Z",
                    }
                ]
            }
        }
    }

    warns = doctor._disabled_attest_key_warnings(cfg, [{"prefix": "bh"}])

    assert len(warns) == 1
    assert "expired disable" in warns[0] and "fail-closed" in warns[0]


def test_furnish_drift_warns_on_tracked_beads(tmp_path):
    root = _furnish_drift_repo(tmp_path, track_beads=True)
    entry = {
        "provider": "github",
        "org": "acme",
        "repo": "zf",
        "prefix": "zf",
        "kind": "prototype",
        "furnish": "none",
    }
    warns = _furnish_warns(root, entry)
    assert any("declared zero-footprint" in w for w in warns)


def test_no_furnish_drift_warning_when_untracked(tmp_path):
    root = _furnish_drift_repo(tmp_path, track_beads=False)
    entry = {
        "provider": "github",
        "org": "acme",
        "repo": "zf",
        "prefix": "zf",
        "kind": "prototype",
        "furnish": "none",
    }
    warns = _furnish_warns(root, entry)
    assert not any("declared zero-footprint" in w for w in warns)


def test_no_furnish_drift_warning_for_furnished_hive(tmp_path):
    root = _furnish_drift_repo(tmp_path, track_beads=True)
    entry = {
        "provider": "github",
        "org": "acme",
        "repo": "zf",
        "prefix": "zf",
        "kind": "prototype",
        "furnish": "full",
    }
    warns = _furnish_warns(root, entry)
    assert not any("declared zero-footprint" in w for w in warns)


# ---- validate_cmd "does it RESOLVE to running tests" nudge (bh-l44i, reworked) -----------
#
# The naive `"test" in cmd` substring check fired on ~every hive following the fleet-wide
# dominant `just check` -> `check: lint lint-md test` -> `uv run pytest` convention (confirmed:
# ~20/20 hives, none of which are actually compile-only). This resolves the recipe through the
# hive's own justfile instead (validate_probe.probe_validate_cmd) — only a fully-resolved,
# provably test-free graph warns; anything unresolvable (no checkout, no justfile, a non-`just`
# command) stays quiet rather than guess.

_TESTED_JUSTFILE = "check: lint test\n\nlint:\n    ruff check\n\ntest:\n    uv run pytest\n"
_COMPILE_ONLY_JUSTFILE = "check: lint typecheck\n\nlint:\n    ruff check\n\ntypecheck:\n    mypy\n"


def _hive_checkout(tmp_path, *, justfile_text=None):
    """A minimal on-disk checkout at the path `_data_warnings` derives for a github/acme/zf
    entry, optionally seeded with a justfile — `probe_validate_cmd` needs a real path to read."""
    path = tmp_path / "github" / "acme" / "zf"
    path.mkdir(parents=True)
    if justfile_text is not None:
        (path / "justfile").write_text(justfile_text)
    (path / ".beads").mkdir()  # avoid tripping the separate "no .beads/" warning in these tests
    return path


def test_validate_cmd_warns_when_unconfigured_and_resolved_test_free(tmp_path):
    entry = {"provider": "github", "org": "acme", "repo": "zf", "prefix": "zf", "kind": "personal"}
    _hive_checkout(tmp_path, justfile_text=_COMPILE_ONLY_JUSTFILE)
    warns = doctor._data_warnings({}, tmp_path, [entry], set(), set(), set(), set())
    assert any(
        "validate_cmd defaults to" in w and "does not look like it runs tests" in w for w in warns
    )


def test_validate_cmd_silent_when_resolved_to_tests(tmp_path):
    """PINNED (bh-l44i rework acceptance): `just check` with a justfile whose `check` recipe
    transitively runs pytest — this repo's own dominant shape — must NOT warn."""
    entry = {"provider": "github", "org": "acme", "repo": "zf", "prefix": "zf", "kind": "personal"}
    _hive_checkout(tmp_path, justfile_text=_TESTED_JUSTFILE)
    warns = doctor._data_warnings({}, tmp_path, [entry], set(), set(), set(), set())
    assert not any("validate_cmd defaults to" in w for w in warns)


def test_validate_cmd_silent_when_unresolvable_no_justfile(tmp_path):
    """No justfile at all -> unresolvable -> silent, not a guessed warning — this is the exact
    fleet-wide false positive the coordinator flagged (bh doctor firing on ~20/20 hives)."""
    entry = {"provider": "github", "org": "acme", "repo": "zf", "prefix": "zf", "kind": "personal"}
    _hive_checkout(tmp_path, justfile_text=None)
    warns = doctor._data_warnings({}, tmp_path, [entry], set(), set(), set(), set())
    assert not any("validate_cmd defaults to" in w for w in warns)


def test_validate_cmd_silent_when_no_local_checkout(tmp_path):
    """No checkout on disk at all -> probe gets no root to read -> unresolvable -> silent."""
    entry = {"provider": "github", "org": "acme", "repo": "zf", "prefix": "zf", "kind": "personal"}
    warns = doctor._data_warnings({}, tmp_path, [entry], set(), set(), set(), set())
    assert not any("validate_cmd defaults to" in w for w in warns)


def test_validate_cmd_silent_when_explicitly_configured(tmp_path):
    entry = {"provider": "github", "org": "acme", "repo": "zf", "prefix": "zf", "kind": "personal"}
    _hive_checkout(tmp_path, justfile_text=_COMPILE_ONLY_JUSTFILE)  # would warn if consulted
    cfg = {"work": {"validate_cmd": "just check"}}  # same text, but a named/deliberate choice
    warns = doctor._data_warnings(cfg, tmp_path, [entry], set(), set(), set(), set())
    assert not any("validate_cmd defaults to" in w for w in warns)


def test_validate_cmd_silent_when_per_hive_override_configured(tmp_path):
    entry = {
        "provider": "github",
        "org": "acme",
        "repo": "zf",
        "prefix": "zf",
        "kind": "personal",
        "work": {"validate_cmd": "sh -c 'just check && just test'"},
    }
    warns = doctor._data_warnings({}, tmp_path, [entry], set(), set(), set(), set())
    assert not any("validate_cmd defaults to" in w for w in warns)


# ---- "N local commits made while not primary" (bh-ytbb.12) -------------------
#
# The doctor-side twin of the pre-push fence hook (test_prepush.py): reuses the SAME
# `guard.primary_state` cached-lease read, so the two can never disagree about who is
# primary. HQ/lease fixtures mirror test_guard_primary.py's — a scratch HQ clone under
# tmp_path with BH_HQ pointed at it, never the operator's real HQ.

import subprocess  # noqa: E402

from beadhive import gitref, guard, host, host_fence, host_lease  # noqa: E402
from test_work import _CLEAN_ENV  # noqa: E402,F401 — reused for the dated-commit helper below

_PREFIX = "zf"
_THIS_HOST = "33333333-3333-4333-8333-333333333333"
_OTHER_HOST = "44444444-4444-4444-8444-444444444444"
_T0 = 1_800_000_000.0


@pytest.fixture
def commits_hq(tmp_path, monkeypatch):
    path = tmp_path / "hq"
    path.mkdir()
    _git("init", "-q", cwd=path)
    _git("config", "user.email", "t@example.invalid", cwd=path)
    _git("config", "user.name", "t", cwd=path)
    monkeypatch.setenv("BH_HQ", str(path))
    return path


@pytest.fixture
def commits_this_host(monkeypatch):
    monkeypatch.setattr(host, "host_id", lambda: _THIS_HOST)
    return _THIS_HOST


def _commits_record_lease(hq_dir, lease):
    sha = gitref.write_object(lease.to_record(), cwd=hq_dir)
    gitref.set_local(host_lease.lease_ref(_PREFIX), sha, cwd=hq_dir)


def _commits_lease(host_id, *, adopted_at, ttl=600.0, label="deskmac"):
    return host_lease.HostLease(
        host_id=host_id,
        label=label,
        epoch=1,
        adopted_at=adopted_at,
        expires_at=host_lease.now_stamp(_T0 + ttl),
    )


def _commit_on_dolt_data(repo, message, *, at):
    """A commit on `refs/dolt/data` dated `at` (epoch seconds) — a faithful stand-in for a
    real bd write, same technique test_host_fence.py's `_stage_data` uses. `_git` (imported
    from test_work) has no `env=` seam, so both dates are set directly via subprocess."""
    stamp = host_lease.now_stamp(at)
    env = {**_CLEAN_ENV, "GIT_AUTHOR_DATE": stamp, "GIT_COMMITTER_DATE": stamp}
    subprocess.run(
        ["git", "commit", "-q", "--allow-empty", "-m", message],
        cwd=str(repo),
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )
    sha = _git("rev-parse", "HEAD", cwd=repo).stdout.strip()
    _git("update-ref", host_fence.DATA_REF, sha, cwd=repo)
    return sha


def _commits_entry(prefix=_PREFIX):
    return {
        "provider": "github",
        "org": "acme",
        "repo": "zf",
        "prefix": prefix,
        "kind": "prototype",
        "furnish": "none",
    }


def test_zero_when_never_adopted(tmp_path):
    """No HQ clone at all on this host — single-host default, nothing to check."""
    n, holder = doctor._local_commits_while_not_primary({}, _commits_entry(), tmp_path)
    assert (n, holder) == (0, "")


def test_zero_when_this_host_is_primary(commits_hq, commits_this_host, monkeypatch, tmp_path):
    monkeypatch.setattr(host_lease.time, "time", lambda: _T0 + 1)
    lease = _commits_lease(_THIS_HOST, adopted_at=host_lease.now_stamp(_T0))
    _commits_record_lease(commits_hq, lease)
    n, holder = doctor._local_commits_while_not_primary({}, _commits_entry(), tmp_path)
    assert (n, holder) == (0, "")


def test_counts_only_commits_after_the_current_holders_adoption(
    commits_hq, commits_this_host, monkeypatch, tmp_path
):
    """The bounded semantics: a commit made BEFORE primacy passed to the current holder does
    not count (ordinary unpushed local work, not evidence of writing while not primary) —
    only commits dated strictly after `adopted_at` do."""
    repo = tmp_path / "hive"
    repo.mkdir()
    _git("init", "-q", cwd=repo)
    _git("config", "user.email", "t@example.invalid", cwd=repo)
    _git("config", "user.name", "t", cwd=repo)
    _commit_on_dolt_data(repo, "before-handoff", at=_T0 - 3600)  # while this host WAS primary
    _commit_on_dolt_data(repo, "after-handoff-1", at=_T0 + 60)  # after the OTHER host adopted
    _commit_on_dolt_data(repo, "after-handoff-2", at=_T0 + 120)

    monkeypatch.setattr(host_lease.time, "time", lambda: _T0 + 200)
    _commits_record_lease(
        commits_hq, _commits_lease(_OTHER_HOST, adopted_at=host_lease.now_stamp(_T0))
    )

    n, holder = doctor._local_commits_while_not_primary({}, _commits_entry(), repo)
    assert n == 2
    assert holder == _OTHER_HOST


def test_data_warnings_includes_the_new_line(commits_hq, commits_this_host, monkeypatch, tmp_path):
    root = _furnish_drift_repo(tmp_path, track_beads=False)
    repo = root / "github" / "acme" / "zf"
    _commit_on_dolt_data(repo, "after-handoff", at=_T0 + 60)
    monkeypatch.setattr(host_lease.time, "time", lambda: _T0 + 200)
    _commits_record_lease(
        commits_hq, _commits_lease(_OTHER_HOST, adopted_at=host_lease.now_stamp(_T0))
    )

    warns = _furnish_warns(root, _commits_entry())

    assert any("local commits made while not primary" in w for w in warns)
    assert any(_OTHER_HOST in w for w in warns)


def test_data_warnings_silent_when_this_host_is_primary(
    commits_hq, commits_this_host, monkeypatch, tmp_path
):
    root = _furnish_drift_repo(tmp_path, track_beads=False)
    repo = root / "github" / "acme" / "zf"
    _commit_on_dolt_data(repo, "after-handoff", at=_T0 + 60)
    monkeypatch.setattr(host_lease.time, "time", lambda: _T0 + 200)
    _commits_record_lease(
        commits_hq, _commits_lease(_THIS_HOST, adopted_at=host_lease.now_stamp(_T0))
    )

    warns = _furnish_warns(root, _commits_entry())

    assert not any("local commits made while not primary" in w for w in warns)


def test_local_commits_check_reuses_guard_primary_state(monkeypatch, tmp_path):
    """DRY guard: the doctor check must go through `guard.primary_state`, not reinvent its
    own primacy read — else the hook and doctor could silently disagree."""
    calls = []

    def spy(*, cfg=None, entry=None):
        calls.append(entry)
        return None

    monkeypatch.setattr(guard, "primary_state", spy)
    doctor._local_commits_while_not_primary({}, _commits_entry(), tmp_path)
    assert calls == [_commits_entry()]


def test_epoch_fence_posture_is_silent_before_multi_host_adoption(monkeypatch, tmp_path):
    (tmp_path / ".beads").mkdir()
    monkeypatch.setattr(guard, "primary_state", lambda **_kw: None)
    assert doctor._epoch_fence_posture_warning({}, _commits_entry(), tmp_path) is None


def test_epoch_fence_posture_exposes_non_atomic_and_raw_bd_bypasses(
    commits_hq, commits_this_host, monkeypatch, tmp_path
):
    (tmp_path / ".beads").mkdir()
    monkeypatch.setattr(host_lease.time, "time", lambda: _T0 + 1)
    _commits_record_lease(
        commits_hq, _commits_lease(_THIS_HOST, adopted_at=host_lease.now_stamp(_T0))
    )

    warning = doctor._epoch_fence_posture_warning({}, _commits_entry(), tmp_path)

    assert warning is not None
    assert "UNENFORCEABLE" in warning
    assert "CAS→push window is not atomic" in warning
    assert "raw `bd dolt push` bypasses bh" in warning
    assert "bh hive sync remotes --push" in warning


# ---- home layout drift (bh-cmqp.3) --------------------------------------------------------
#
# `_sandbox_bh_home` (conftest.py, autouse) already isolates `config.home()` to a per-test
# tmpdir seeded with a bare config.yaml — these tests add/remove entries under THAT dir, never
# a real one, and drive `_data_layout`/`_data_warnings` with an explicit `cfg` dict rather than
# `config.load()` so `worktrees.ephemeral`/`worktrees.path` can vary per test without writing
# YAML.


def test_layout_clean_default_host_has_no_findings(monkeypatch):
    """A freshly-seeded home (just config.yaml, ephemeral worktrees — the conftest default)
    reports nothing: every fixed/known entry is either absent or accounted for."""
    monkeypatch.setattr(config, "worktrees_root", lambda _cfg=None: config.home() / "active")
    d = doctor._data_layout({})
    assert d == {
        "unclassified": [],
        "legacy_worktrees_root": None,
        "stray_worktree_dirs": [],
    }


def test_layout_flags_an_unrecognized_entry():
    (config.home() / "mystery-dir").mkdir()
    d = doctor._data_layout({})
    assert d["unclassified"] == ["mystery-dir"]


def test_layout_known_fixed_entries_are_not_flagged():
    home = config.home()
    dirs = ("hq-backups", "backups", "retros", "payload", "native")
    for name in doctor._KNOWN_HOME_ENTRIES:
        (home / name).mkdir() if name in dirs else (home / name).touch()
    d = doctor._data_layout({})
    assert d["unclassified"] == []


def test_layout_configurable_entry_resolved_dynamically_not_hardcoded():
    """hq/hub/cache aren't in the fixed known-entries set — their expected name comes from
    their own accessor, so a differently-named-but-still-under-home() store isn't flagged."""
    home = config.home()
    (home / "hq").mkdir()  # config.hq_dir() default — matches without any cfg override
    d = doctor._data_layout({})
    assert d["unclassified"] == []


def test_layout_persistent_worktrees_root_is_not_flagged_as_unclassified():
    home = config.home()
    (home / "wt").mkdir()
    cfg = {"worktrees": {"ephemeral": False, "path": str(home / "wt")}}
    d = doctor._data_layout(cfg)
    assert d["unclassified"] == []


def test_layout_ephemeral_worktrees_root_still_flagged_when_present():
    """Ephemeral mode's root lives outside home() (OS temp) — a directory under home() with
    that name is NOT the active root and stays unclassified."""
    home = config.home()
    (home / "wt").mkdir()
    d = doctor._data_layout({})  # ephemeral defaults True — worktrees_root() is OS-temp
    assert d["unclassified"] == ["wt"]


def test_legacy_worktrees_root_detected_when_active_root_differs():
    home = config.home()
    (home / "worktrees").mkdir()  # the pre-worktrees.path default fallback, now stale
    cfg = {"worktrees": {"ephemeral": False, "path": str(home / "wt")}}
    d = doctor._data_layout(cfg)
    assert d["legacy_worktrees_root"] == str(home / "worktrees")
    assert d["unclassified"] == []  # gets its own warning, not double-reported as unclassified


def test_legacy_worktrees_root_absent_is_not_reported():
    cfg = {"worktrees": {"ephemeral": False, "path": str(config.home() / "wt")}}
    assert doctor._data_layout(cfg)["legacy_worktrees_root"] is None


def test_legacy_worktrees_root_ignored_when_worktrees_ephemeral():
    (config.home() / "worktrees").mkdir()
    assert doctor._data_layout({})["legacy_worktrees_root"] == str(config.home() / "worktrees")


def test_layout_reports_stray_leaf_under_legacy_root(monkeypatch):
    monkeypatch.setattr(config, "worktrees_root", lambda _cfg=None: config.home() / "active")
    stray = config.home() / "worktrees" / "github" / "o" / "r" / "orphan"
    stray.mkdir(parents=True)

    assert doctor._data_layout({})["stray_worktree_dirs"] == [str(stray)]


def test_legacy_worktrees_root_none_when_it_IS_the_active_root():
    home = config.home()
    (home / "worktrees").mkdir()
    cfg = {"worktrees": {"ephemeral": False, "path": str(home / "worktrees")}}
    assert doctor._data_layout(cfg)["legacy_worktrees_root"] is None


def test_data_warnings_includes_layout_findings(tmp_path):
    home = config.home()
    (home / "worktrees").mkdir()
    (home / "mystery-dir").mkdir()
    cfg = {"worktrees": {"ephemeral": False, "path": str(home / "wt")}}

    warns = doctor._data_warnings(cfg, tmp_path, [], set(), set(), set(), set())

    assert any("legacy worktrees root" in w for w in warns)
    assert any("unrecognized ~/.beadhive entry" in w and "mystery-dir" in w for w in warns)


# ---- HQ ahead-of-remote warning (bh-z9hl acceptance: doctor/ready surfaces drift) --------


def _hq_cfg(*, registered: bool = True) -> dict:
    entry = {"provider": "local", "org": "factory", "repo": "hq", "prefix": "hq", "kind": "hq"}
    return {"managed_repos": [entry] if registered else []}


def _wired_hq(tmp_path) -> Path:
    """A real HQ working tree pushed (with `-u`) to a real local bare remote."""
    hq_dir = tmp_path / "hq"
    hq_dir.mkdir()
    _git("init", "-q", "-b", "main", cwd=hq_dir)
    _git("config", "user.email", "t@hq", cwd=hq_dir)
    _git("config", "user.name", "T", cwd=hq_dir)
    (hq_dir / "f.txt").write_text("a\n")
    _git("add", ".", cwd=hq_dir)
    _git("commit", "-qm", "init", cwd=hq_dir)

    remote = tmp_path / "remote.git"
    _git("init", "-q", "--bare", "-b", "main", str(remote), cwd=tmp_path)
    _git("remote", "add", "origin", str(remote), cwd=hq_dir)
    _git("push", "-q", "-u", "origin", "main", cwd=hq_dir)
    return hq_dir


def test_hq_ahead_warning_fires_when_main_is_ahead(tmp_path, monkeypatch):
    hq_dir = _wired_hq(tmp_path)
    (hq_dir / "f.txt").write_text("b\n")
    _git("commit", "-aqm", "drift", cwd=hq_dir)
    monkeypatch.setattr(doctor.config, "hq_dir", lambda: hq_dir)

    warns = doctor._hq_ahead_warnings(_hq_cfg())

    assert len(warns) == 1
    assert "1 commit(s) ahead of origin/main" in warns[0]
    assert f"{config.BINARY_ALIAS} hq push" in warns[0]


def test_hq_ahead_warning_silent_when_clean(tmp_path, monkeypatch):
    hq_dir = _wired_hq(tmp_path)
    monkeypatch.setattr(doctor.config, "hq_dir", lambda: hq_dir)

    assert doctor._hq_ahead_warnings(_hq_cfg()) == []


def test_hq_ahead_warning_silent_when_hq_not_registered(tmp_path, monkeypatch):
    hq_dir = _wired_hq(tmp_path)
    (hq_dir / "f.txt").write_text("b\n")
    _git("commit", "-aqm", "drift", cwd=hq_dir)
    monkeypatch.setattr(doctor.config, "hq_dir", lambda: hq_dir)

    assert doctor._hq_ahead_warnings(_hq_cfg(registered=False)) == []


def test_hq_ahead_warning_silent_when_no_local_checkout(tmp_path, monkeypatch):
    monkeypatch.setattr(doctor.config, "hq_dir", lambda: tmp_path / "nope")

    assert doctor._hq_ahead_warnings(_hq_cfg()) == []


def test_hq_ahead_warning_feeds_data_warnings(tmp_path, monkeypatch):
    """The HQ-ahead check is wired into `_data_warnings` (what `bh doctor` actually renders),
    not just callable in isolation."""
    hq_dir = _wired_hq(tmp_path)
    (hq_dir / "f.txt").write_text("b\n")
    _git("commit", "-aqm", "drift", cwd=hq_dir)
    monkeypatch.setattr(doctor.config, "hq_dir", lambda: hq_dir)

    warns = doctor._data_warnings(_hq_cfg(), tmp_path, [], set(), set(), set(), set())

    assert any("ahead of origin/main" in w for w in warns)


# ---- posture-2 legacy-plane advice (bh-vmdq.4) --------------------------------


def test_a_managed_install_says_nothing_about_migrating(monkeypatch):
    """SILENCE IS THE FEATURE on every plane but PyPI. Advice that fires where it does not apply
    is how a report stops being read, so this asserts the absence rather than the wording."""
    from beadhive import doctor, install_plane

    monkeypatch.setattr(install_plane, "detect", lambda: install_plane.PROVISIONED)
    assert doctor._legacy_plane() is None


def test_a_legacy_install_names_the_tools_missing_on_THIS_machine(monkeypatch):
    """A recommendation an operator cannot connect to their own box is noise. The advice is built
    from setup's own probe answer, not from a hardcoded list that would drift from deps.py."""
    from beadhive import doctor, install_plane, setup

    monkeypatch.setattr(install_plane, "detect", lambda: install_plane.PYPI)
    monkeypatch.setattr(
        setup,
        "probe_tools",
        lambda: {
            "bd": {"found": False, "version": None},
            "dolt": {"found": True, "version": "2.2.3"},
            "gh": {"found": False, "version": None},
            "git-workspace": {"found": True, "version": "1.10.1"},
        },
    )
    assert doctor._legacy_plane() == {"unmanaged": ["bd", "gh"]}


def test_the_partially_migrated_middle_is_not_read_as_either_extreme(monkeypatch):
    """THE AWKWARD CASE THIS BEAD EXISTS FOR. Someone with all four tools present is still on the
    unmanaged path — present is not pinned. Suppressing the advice here would tell a
    half-migrated operator they were done; the empty list must NOT mean 'nothing to say'."""
    from beadhive import doctor, install_plane, setup

    monkeypatch.setattr(install_plane, "detect", lambda: install_plane.PYPI)
    monkeypatch.setattr(
        setup, "probe_tools", lambda: {n: {"found": True, "version": "x"} for n in ("bd", "dolt")}
    )
    advice = doctor._legacy_plane()

    assert advice == {"unmanaged": []}  # still advice, just with nothing missing
    assert advice is not None


def test_the_legacy_line_never_promises_an_automatic_migration(capsys):
    """bh-cgcg.3 (the workspace half) is unlanded. Claiming a command that does not exist is worse
    than admitting a manual step, so the text points at the doc that is honest about it."""
    from beadhive import doctor

    doctor._render_legacy_plane({"unmanaged": ["bd"]})
    out = capsys.readouterr().out

    assert "UPGRADING.md" in out
    assert "bd" in out
    for promise in ("automatically", "bh migrate", "will migrate"):
        assert promise not in out


def test_the_legacy_line_says_move_off_and_names_the_native_route(capsys):
    from beadhive import doctor

    doctor._render_legacy_plane({"unmanaged": []})
    out = capsys.readouterr().out

    assert "move off" in out
    assert "brew install beadhive/tap/beadhive" in out
    assert "uv tool upgrade" not in out


@pytest.mark.parametrize("plane", ["native", "flake"])
def test_no_legacy_line_on_a_native_or_flake_install(monkeypatch, plane):
    from beadhive import doctor, install_plane

    monkeypatch.setattr(install_plane, "detect", lambda: plane)
    assert doctor._legacy_plane() is None


def test_no_legacy_line_at_all_when_there_is_nothing_to_say(capsys):
    from beadhive import doctor

    doctor._render_legacy_plane(None)
    assert capsys.readouterr().out == ""


# ---- bh-y3lp Defect A: the signature gate must not sit disarmed where it would work ----


_HIVES = [{"prefix": "aa"}, {"prefix": "bb"}]


def test_a_disarmed_signing_gate_is_named_when_this_host_could_enforce_it(monkeypatch):
    """The state that produced bh-y3lp: a host whose commits verify as G, with the merge gate
    left off, so nothing local catches an unsigned commit before the forge does."""
    monkeypatch.setattr(git_identity, "signing_summary", lambda: (True, "verifies as G"))
    monkeypatch.setattr(config, "enforce_signing", lambda _cfg, e: e["prefix"] == "bb")

    warns = doctor._disarmed_signing_gate_warnings({}, _HIVES)

    assert len(warns) == 1
    assert "aa" in warns[0] and "bb" not in warns[0]  # only the disarmed one
    assert "work.enforce_signing true" in warns[0]  # and it says how to arm it


def test_no_nagging_on_a_host_that_could_not_enforce_it_anyway(monkeypatch):
    """Arming the gate on a host with no usable trust chain refuses EVERY merge (git reports
    even a signed commit as N/U without allowed_signers) — so this must stay silent there."""
    monkeypatch.setattr(git_identity, "signing_summary", lambda: (False, "no key"))
    monkeypatch.setattr(config, "enforce_signing", lambda _cfg, _e: False)

    assert doctor._disarmed_signing_gate_warnings({}, _HIVES) == []


# ---- bh-xonqg: a dolt server on a deleted datadir --------------------------------
#
# Measured on beadhive-factory: a server started 2026-08-05 survived a wipe-and-reinstall, its
# datadir was unlinked underneath it, and it kept LISTENING on 3308 for ~30 hours. Clients that
# check liveness by connecting saw a healthy server and then hung. The check must therefore key
# on the DELETED DIRECTORY, not on whether the port answers.


def _fake_proc_tree(monkeypatch, *, pid: str, cwd: Path, has_proc: bool = True):
    """Stand in for /proc + pgrep. The function imports shutil/subprocess locally, so the real
    stdlib modules are the patch targets."""
    import shutil as _shutil
    import subprocess as _subprocess

    monkeypatch.setattr(doctor.Path, "is_dir", lambda self: has_proc, raising=False)
    monkeypatch.setattr(_shutil, "which", lambda _b: "/usr/bin/pgrep")
    monkeypatch.setattr(
        _subprocess, "run", lambda *_a, **_k: SimpleNamespace(stdout=f"{pid}\n", returncode=0)
    )
    monkeypatch.setattr(doctor.Path, "resolve", lambda self, strict=False: cwd, raising=False)


def test_a_dolt_server_on_a_deleted_datadir_is_named(tmp_path, monkeypatch):
    gone = tmp_path / "shared-server" / "dolt"  # never created: stands for the unlinked dir
    _fake_proc_tree(monkeypatch, pid="294641", cwd=gone)

    warns = doctor._orphaned_dolt_server_warnings()

    assert len(warns) == 1
    assert "294641" in warns[0]
    assert "DELETED" in warns[0]


def test_a_healthy_dolt_server_is_silent(tmp_path, monkeypatch):
    live = tmp_path / "live"
    live.mkdir()
    _fake_proc_tree(monkeypatch, pid="1234", cwd=live)

    assert doctor._orphaned_dolt_server_warnings() == []


def test_no_proc_filesystem_says_nothing_rather_than_guessing(tmp_path, monkeypatch):
    """macOS has no /proc. The check must degrade to silence, not to a false positive."""
    _fake_proc_tree(monkeypatch, pid="1", cwd=tmp_path / "gone", has_proc=False)
    assert doctor._orphaned_dolt_server_warnings() == []


# ---- bh-s9cdk: split-brain Dolt lineage is named, not left to a hand-run merge-base -------------


def _lineage_hive(tmp_path: Path, database: str = "bh") -> Path:
    """A hive dir with a real (empty) embedded-store `.dolt/` directory — enough for
    `store_locator.has_embedded_store` to be true without a real bd store."""
    db_dir = tmp_path / ".beads" / "embeddeddolt" / database
    (db_dir / ".dolt").mkdir(parents=True)
    return tmp_path


def test_split_brain_lineage_is_named_when_probe_reports_it(tmp_path, monkeypatch):
    path = _lineage_hive(tmp_path)
    monkeypatch.setattr(
        dolt_health,
        "probe_embedded_lineage",
        lambda db_dir: dolt_health.LineageProbeResult(
            dolt_health.LINEAGE_SPLIT_BRAIN, "dolt merge-base main remotes/origin/main: boom"
        ),
    )

    warn = doctor._split_brain_lineage_warning({"prefix": "bh"}, path)

    assert warn is not None
    assert "SPLIT-BRAIN" in warn
    assert "bh" in warn
    assert "not a row-level merge conflict" in warn.lower()
    assert "re-hydrate the non-canonical host" in warn


def test_no_lineage_warning_when_probe_reports_a_common_ancestor(tmp_path, monkeypatch):
    path = _lineage_hive(tmp_path)
    monkeypatch.setattr(
        dolt_health,
        "probe_embedded_lineage",
        lambda db_dir: dolt_health.LineageProbeResult(
            dolt_health.LINEAGE_COMMON_ANCESTOR, "common ancestor abc123"
        ),
    )

    assert doctor._split_brain_lineage_warning({"prefix": "bh"}, path) is None


def test_no_lineage_warning_when_probe_is_unknown(tmp_path, monkeypatch):
    """An unresolvable remote-tracking branch (never fetched) must stay silent, not escalate an
    unverified state into a false split-brain report."""
    path = _lineage_hive(tmp_path)
    monkeypatch.setattr(
        dolt_health,
        "probe_embedded_lineage",
        lambda db_dir: dolt_health.LineageProbeResult(dolt_health.LINEAGE_UNKNOWN, "not fetched"),
    )

    assert doctor._split_brain_lineage_warning({"prefix": "bh"}, path) is None


def test_no_lineage_warning_for_a_non_embedded_hive(tmp_path):
    """No `.beads/embeddeddolt/` at all — the probe must never even be reached."""
    assert doctor._split_brain_lineage_warning({"prefix": "bh"}, tmp_path) is None


# ---- a missing required binary is NAMED, never silently absorbed (bh-7m2h9) --------------------


def test_doctor_names_a_required_dep_that_is_not_on_path(monkeypatch):
    """`bh doctor` must report bd's absence as a check, not die on it and not quietly proceed.

    The measured failure had a second, worse half: after the crash, a host survey recorded a
    FALSE finding — a hive reported as missing a checkout — which was really doctor dying before
    it could evaluate that check. So "no traceback" is not enough; the absence has to be stated,
    or a silent 127 turns a loud failure into a quiet wrong answer."""
    import shutil as _shutil

    # Every dep resolves except the planted one: the real host's inventory (a runner without
    # git-workspace, say) must not add warnings the test did not plant.
    monkeypatch.setattr(_shutil, "which", lambda b, *a, **k: None if b == "bd" else f"/usr/bin/{b}")

    warns = doctor._missing_required_dep_warnings()

    assert len(warns) == 1
    assert "'bd' is NOT on PATH" in warns[0]
    assert "treat the rest of this report as partial" in warns[0]


def test_doctor_distinguishes_a_path_problem_from_a_missing_install(monkeypatch, tmp_path):
    """The reproduction was specifically a PATH problem — bd installed ONLY at
    ~/.nix-profile/bin/bd, with that directory on no shell's PATH — so the remedy must say
    "add this to PATH", not "install it"."""
    import shutil as _shutil

    profile_bin = tmp_path / ".nix-profile" / "bin"
    profile_bin.mkdir(parents=True)
    (profile_bin / "bd").write_text("#!/bin/sh\n")
    monkeypatch.setattr(doctor.Path, "home", staticmethod(lambda: tmp_path))

    # Every dep resolves except the planted one: the real host's inventory (a runner without
    # git-workspace, say) must not add warnings the test did not plant.
    monkeypatch.setattr(_shutil, "which", lambda b, *a, **k: None if b == "bd" else f"/usr/bin/{b}")

    (warn,) = doctor._missing_required_dep_warnings()

    assert "PATH problem, not a missing install" in warn
    assert str(profile_bin) in warn


def test_doctor_is_silent_when_every_required_dep_resolves(monkeypatch):
    """No noise on a healthy seat."""
    import shutil as _shutil

    monkeypatch.setattr(_shutil, "which", lambda b, *a, **k: f"/usr/bin/{b}")

    assert doctor._missing_required_dep_warnings() == []


def test_doctor_private_state_inventory_reports_candidates_without_mutation(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git("init", "-q", cwd=repo)
    legacy = repo / ".git/bh-validation-ledger.json"
    legacy.write_text("[]\n")
    run = repo / ".git/bh/validation/runs/run-old"
    run.mkdir(parents=True)
    manifest = run / "manifest.json"
    manifest.write_text(json.dumps({"run_id": "run-old", "lifecycle": "abandoned"}) + "\n")
    before = {path: path.stat().st_mtime_ns for path in (legacy, manifest)}

    warnings = doctor._legacy_validation_warnings({"prefix": "bh"}, repo)

    assert any("legacy Beadhive private state" in warning for warning in warnings)
    assert any("abandoned validation runs" in warning for warning in warnings)
    assert {path: path.stat().st_mtime_ns for path in before} == before


def test_doctor_distinguishes_protected_state_from_cleanup_candidate(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git("init", "-q", cwd=repo)
    marker = repo / ".git/bh/release/bump-gate.json"
    marker.parent.mkdir(parents=True)
    marker.write_text("corrupt\n")
    log = repo / ".bh/release/bump-gates/tree/gate.log"
    log.parent.mkdir(parents=True)
    log.write_text("live-or-unknown\n")

    warnings = doctor._legacy_validation_warnings({"prefix": "bh"}, repo)

    protected = [warning for warning in warnings if "PROTECTED" in warning]
    assert len(protected) == 1
    assert "not a deletion candidate" in protected[0]
    assert not any("release logs without live control owners" in warning for warning in warnings)


# ---- RAM-backed storage + swap (bh-01asp) -----------------------------------

_TMPFS = 0x01021994
_EXT4 = 0xEF53
_GIB = 1024**3


def _fake_ram_host(monkeypatch, tmp_path, *, tmpfs_roles, swap_kb, allow_tmpfs=False, warn_gib=4):
    """Fake statfs / meminfo / fs usage: no real tmpfs or memory pressure involved."""
    import tempfile

    from beadhive import doctor_ram

    roots = {
        "worktrees": tmp_path / "wt",
        "tmpdir": tmp_path / "tmp",
        "bh_home": tmp_path / "home",
        "bh_cache": tmp_path / "cache",
        "bh_hub": tmp_path / "hub",
        "bh_hq": tmp_path / "hq",
    }
    monkeypatch.setattr(doctor.config, "worktrees_root", lambda _c=None: roots["worktrees"])
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(roots["tmpdir"]))
    monkeypatch.setattr(doctor.config, "home", lambda: roots["bh_home"])
    monkeypatch.setattr(doctor.config, "cache_dir", lambda: roots["bh_cache"])
    monkeypatch.setattr(doctor.config, "hub_dir", lambda: roots["bh_hub"])
    monkeypatch.setattr(doctor.config, "hq_dir", lambda: roots["bh_hq"])
    ram_paths = {roots[r] for r in tmpfs_roles}
    monkeypatch.setattr(
        doctor.config, "statfs_type", lambda p: _TMPFS if Path(p) in ram_paths else _EXT4
    )
    monkeypatch.setattr(doctor_ram, "_device_id", lambda p: f"dev:{p}")  # one mount per path
    monkeypatch.setattr(doctor_ram, "_nearest_existing", lambda p: Path(p))
    monkeypatch.setattr(
        doctor_ram.shutil,
        "disk_usage",
        lambda _p: SimpleNamespace(total=32 * _GIB, free=22 * _GIB, used=10 * _GIB),
    )
    meminfo = tmp_path / "meminfo"
    meminfo.write_text(
        f"MemTotal:       49152000 kB\nSwapTotal:      {swap_kb} kB\nSwapFree:       {swap_kb} kB\n"
    )
    monkeypatch.setattr(doctor.config, "worktrees_allow_tmpfs", lambda _c=None: allow_tmpfs)
    monkeypatch.setattr(
        doctor.config, "worktrees_ram_warn_bytes", lambda _c=None: int(warn_gib * _GIB)
    )
    return doctor_ram, meminfo


def test_ram_backed_flags_tmpfs_worktree_root_and_reports_usage(monkeypatch, tmp_path, capsys):
    ram, meminfo = _fake_ram_host(
        monkeypatch, tmp_path, tmpfs_roles=["worktrees", "tmpdir"], swap_kb=0
    )

    data = doctor._data_ram_backed({}, meminfo)

    by_role = {r["role"]: r for r in data["roots"]}
    assert (
        by_role["worktrees"]["memory_backed"] and by_role["worktrees"]["filesystem_type"] == "tmpfs"
    )
    assert by_role["worktrees"]["used_bytes"] == 10 * _GIB
    assert by_role["worktrees"]["total_bytes"] == 32 * _GIB
    assert not by_role["bh_home"]["memory_backed"]
    assert data["swap_absent"] is True and data["swap_total_bytes"] == 0
    assert data["ram_backed_used_bytes"] == 20 * _GIB  # two distinct tmpfs mounts

    warns = ram.warnings(data)
    assert any("worktree root" in w and "tmpfs" in w and "10.0 GiB of 32.0 GiB" in w for w in warns)
    assert any("no swap configured" in w for w in warns)
    # TMPDIR on tmpfs is reported, never flagged on its own
    assert not any(w.startswith(by_role["tmpdir"]["path"]) for w in warns)

    ram.render(data)
    out = capsys.readouterr().out
    assert "# RAM-backed storage" in out and "swap: none" in out and "tmpfs" in out


def test_ram_backed_flags_bh_state_dirs_on_ram(monkeypatch, tmp_path):
    ram, meminfo = _fake_ram_host(monkeypatch, tmp_path, tmpfs_roles=["bh_home"], swap_kb=1_000_000)

    warns = ram.warnings(doctor._data_ram_backed({}, meminfo))

    assert any("bh state dir bh_home" in w for w in warns)
    assert not any("no swap" in w for w in warns)  # swap present


def test_ram_backed_swap_warning_needs_usage_above_threshold(monkeypatch, tmp_path):
    ram, meminfo = _fake_ram_host(
        monkeypatch, tmp_path, tmpfs_roles=["tmpdir"], swap_kb=0, warn_gib=16
    )

    assert (
        ram.warnings(doctor._data_ram_backed({}, meminfo)) == []
    )  # 10 GiB used < 16 GiB, no root flagged

    ram2, meminfo2 = _fake_ram_host(
        monkeypatch, tmp_path, tmpfs_roles=["tmpdir"], swap_kb=0, warn_gib=8
    )
    warns = ram2.warnings(doctor._data_ram_backed({}, meminfo2))
    assert len(warns) == 1 and "no swap configured" in warns[0]


def test_ram_backed_opt_in_and_disable_suppress_warnings(monkeypatch, tmp_path):
    ram, meminfo = _fake_ram_host(
        monkeypatch, tmp_path, tmpfs_roles=["worktrees"], swap_kb=1, allow_tmpfs=True
    )
    # opted in to a tmpfs worktree root and swap exists: reported, not warned
    assert ram.warnings(doctor._data_ram_backed({}, meminfo)) == []

    ram, meminfo = _fake_ram_host(
        monkeypatch, tmp_path, tmpfs_roles=["worktrees", "bh_home"], swap_kb=0, warn_gib=0
    )
    data = doctor._data_ram_backed({}, meminfo)
    assert data["roots"][0]["memory_backed"]  # still reported
    assert ram.warnings(data) == []  # ram_warn_gib: 0 switches the warnings off


def test_ram_backed_unknown_swap_without_meminfo_is_not_a_warning(monkeypatch, tmp_path):
    ram, _ = _fake_ram_host(monkeypatch, tmp_path, tmpfs_roles=["tmpdir"], swap_kb=0, warn_gib=1)

    data = doctor._data_ram_backed({}, tmp_path / "missing-meminfo")

    assert data["swap_total_bytes"] is None and data["swap_absent"] is False
    assert ram.warnings(data) == []


def test_ram_backed_ramfs_usage_is_unknown_not_zero(monkeypatch, tmp_path):
    ram, meminfo = _fake_ram_host(monkeypatch, tmp_path, tmpfs_roles=["worktrees"], swap_kb=1)
    monkeypatch.setattr(doctor.config, "statfs_type", lambda p: 0x858458F6)
    monkeypatch.setattr(ram.shutil, "disk_usage", lambda _p: SimpleNamespace(total=0, free=0))

    row = doctor._data_ram_backed({}, meminfo)["roots"][0]

    assert row["filesystem_type"] == "ramfs" and row["used_bytes"] is None


def test_ram_warn_gib_config_default_and_fallback():
    assert config.worktrees_ram_warn_bytes({}) == 4 * _GIB
    assert config.worktrees_ram_warn_bytes({"worktrees": {"ram_warn_gib": 0}}) == 0
    assert config.worktrees_ram_warn_bytes({"worktrees": {"ram_warn_gib": 1.5}}) == int(1.5 * _GIB)
    assert config.worktrees_ram_warn_bytes({"worktrees": {"ram_warn_gib": "junk"}}) == 4 * _GIB


# --- bh-resac: the daemon's bearer verifier is never recorded under a temporary directory ---
# On the operator Mac the daemon could not start after an upgrade: its configuration named a
# temporary verifier file that had since been deleted. Durable config now refuses such a path
# at write time; daemon start, setup and doctor name a missing verifier with its provisioning
# recipe instead of a bare failure.

_VERIFIER_KEY = "host.daemon.auth.credential_file"


def _provision(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    daemon_auth.provision_credential_file(
        path,
        credential_id="operator-ui",
        audience="beadhive-host",
        principal="operator:local",
        scopes=(AuthScope.OPERATOR_READ,),
        expires_at=int(time.time()) + 3600,
    )
    return path


def _daemon(path: Path) -> dict:
    return {"host": {"daemon": {"enabled": True, "auth": {"credential_file": str(path)}}}}


@pytest.fixture
def temporary(monkeypatch, tmp_path):
    """``tmp_path/tmp`` is this host's only temporary directory; ``tmp_path/home`` is durable."""
    root = tmp_path / "tmp"
    root.mkdir()
    monkeypatch.setattr(daemon_config, "temporary_roots", lambda: (root.resolve(),))
    return root


def test_temporary_root_recognises_platform_temp_directories(monkeypatch):
    monkeypatch.setenv("TMPDIR", "/var/folders/xy/T")
    assert daemon_config.temporary_root("/tmp/verifier.json") is not None
    assert daemon_config.temporary_root("/var/folders/xy/T/verifier.json") is not None
    assert daemon_config.temporary_root("/private/var/folders/ab/T/v.json") is not None
    assert daemon_config.temporary_root("/Users/operator/.beadhive/verifier.json") is None
    assert daemon_config.temporary_root("relative/verifier.json") is None
    assert daemon_config.temporary_root(None) is None


def test_config_write_refuses_a_temporary_verifier_path(temporary, tmp_path):
    for dotted, raw, as_json in (
        (_VERIFIER_KEY, str(temporary / "verifier.json"), False),
        ("host.daemon", f'{{"auth": {{"credential_file": "{temporary}/v.json"}}}}', True),
        ("host.daemon.auth", f'{{"credential_file": "{temporary}/v.json"}}', True),
    ):
        result = config.set_value(dotted, raw, as_json=as_json, cfg={})
        assert not result["ok"], dotted
        message = " ".join(item["message"] for item in result["problems"])
        assert "temporary directory" in message and "HOST-DAEMON.md" in message
    durable = config.set_value(_VERIFIER_KEY, str(tmp_path / "home" / "verifier.json"), cfg={})
    assert durable["ok"], durable["problems"]


def test_upgrade_that_cleared_a_temporary_verifier_names_it_with_the_recipe(
    temporary, tmp_path, monkeypatch
):
    """The reinstall path: a verifier recorded under a temp dir before the guard existed."""
    verifier = _provision(temporary / "daemon-credentials.json")
    settings = HostDaemonConfig.model_validate(_daemon(verifier)["host"]["daemon"])
    # Works today, but setup and doctor warn that it will not survive.
    daemon_config.validate_for_listener_startup(settings)
    advisories = daemon_supervisor.setup_advisories(_daemon(verifier))
    assert [item["id"] for item in advisories][-1] == "host-daemon-verifier"
    assert "temporary directory" in advisories[-1]["message"]
    assert "HOST-DAEMON.md" in advisories[-1]["message"]

    verifier.unlink()  # the upgrade / reboot cleared the temp directory
    with pytest.raises(DaemonConfigurationError) as refused:
        daemon_config.validate_for_listener_startup(settings)
    message = str(refused.value)
    assert str(verifier) in message and "does not exist" in message
    assert "recorded under the temporary directory" in message
    assert "provision_credential_file" in message
    problems = doctor._data_daemon_verifier(_daemon(verifier))
    assert len(problems) == 1 and "does not exist" in problems[0]
    advisory = daemon_supervisor.setup_advisories(_daemon(verifier))[0]
    assert advisory["id"] == "host-daemon-structural" and "HOST-DAEMON.md" in advisory["message"]

    # `bh host daemon serve` names it too, instead of a traceback.
    from beadhive.cli import app

    config.save(_daemon(verifier))
    result = CliRunner().invoke(app, ["host", "daemon", "serve"])
    assert result.exit_code == 1
    assert "does not exist" in result.output and "HOST-DAEMON.md" in result.output

    # Reprovisioned into the durable owner-only location, everything is clean.
    durable = _provision(tmp_path / "home" / "daemon-credentials.json")
    assert durable.stat().st_mode & 0o077 == 0
    settings = HostDaemonConfig.model_validate(_daemon(durable)["host"]["daemon"])
    daemon_config.validate_for_listener_startup(settings)
    assert doctor._data_daemon_verifier(_daemon(durable)) == []
    assert daemon_config.verifier_advisories(settings) == []


def test_missing_durable_verifier_is_named_without_a_temporary_cause(temporary, tmp_path):
    missing = tmp_path / "home" / "daemon-credentials.json"
    settings = HostDaemonConfig.model_validate(_daemon(missing)["host"]["daemon"])
    with pytest.raises(DaemonConfigurationError, match="does not exist; provision") as refused:
        daemon_config.validate_for_listener_startup(settings)
    assert "recorded under the temporary directory" not in str(refused.value)


def test_data_store_engine_reports_server_credentials_only_when_configured(
    prefix_hive, no_host_dolt_servers, monkeypatch
):
    from beadhive import dolt_health, dolt_server_credentials

    _write_dolt_metadata(prefix_hive.main, dolt_mode="server")
    monkeypatch.setattr(
        doctor.dolt_health,
        "probe_shared_server",
        lambda **k: doctor.dolt_health.ProbeResult(True, "ok"),
    )
    cfg = _cfg_one_hive("mr")
    assert "server_credentials" not in doctor._data_store_engine(cfg)

    ref = {"config_path": "/etc/fnox.toml", "profile": "default"}
    cfg["dolt"] = {
        "server_credentials": "host",
        "remote_credentials": {
            "host": {
                "source": "fnox",
                "access_key_id": {**ref, "key": "k"},
                "secret_access_key": {**ref, "key": "s"},
            }
        },
    }
    monkeypatch.setattr(
        dolt_health,
        "running_servers",
        lambda **k: [dolt_health.RunningServer(5, "/d", True, "", "shared")],
    )
    monkeypatch.setattr(dolt_server_credentials, "read_proc_environ", lambda pid: {"PATH": "x"})
    block = doctor._data_store_engine(cfg)["server_credentials"]
    assert block["servers"][0]["state"] == "missing"
    assert any("restart" in line for line in block["lines"])


# ---- tracker adapter rows (T2 of the tracker.adapter ADR) -----------------------------------

_TRACKER_TOKEN = "ghp_" + "A1b2C3d4E5" * 4


def _tracker_cfg(*, adapter="tracker-github", plugins=None, kind="") -> dict:
    stores = {"public": {"source": "github-issues"}}
    if adapter:
        stores["public"]["adapter"] = adapter
    entry = {
        "provider": "github",
        "org": "octo",
        "repo": "widgets",
        "prefix": "w",
        "stores": stores,
    }
    if kind:
        entry["kind"] = kind
    cfg: dict = {"managed_repos": [entry]}
    if plugins is not None:
        cfg["plugins"] = plugins
    return cfg


def _with_test_manifest(monkeypatch, installed=True):
    from beadhive.bootstrap import tracker as tracker_module
    from beadhive.kernel.plugins import (
        BuiltInManifestSource,
        ManifestDocument,
        ManifestProvenance,
    )

    doc = {
        "capabilities": {"provides": [{"api_version": 1, "id": "tracker.adapter"}]},
        "compatibility": {
            "beadhive": {"maximum_exclusive": "1.0.0", "minimum_inclusive": "0.15.0"},
            "plugin_kernel": {"maximum_exclusive": "2.0.0", "minimum_inclusive": "1.0.0"},
        },
        "configuration": {
            "legacy_namespaces": [],
            "namespace": "plugins.tracker-github",
            "schema_artifact": None,
        },
        "lifecycle": {"subscriptions": []},
        "manifest_version": 1,
        "plugin_id": "tracker-github",
        "plugin_version": "1.0.0",
        "presentation": {"cli": []},
        "security": {"credentials": [], "executables": [], "permissions": []},
    }
    docs = (ManifestDocument(ManifestProvenance("test-only", "t.json"), json.dumps(doc).encode()),)
    source = BuiltInManifestSource(docs if installed else ())
    monkeypatch.setattr(tracker_module, "builtin_manifest_source", lambda: source)


def test_doctor_tracker_section_is_empty_and_silent_when_no_store_binds_an_adapter(
    monkeypatch, capsys
):
    from beadhive.bootstrap import tracker as tracker_module

    def forbidden(**_kwargs):
        raise AssertionError("an unbound fleet must not build the tracker composition")

    monkeypatch.setattr(tracker_module, "compose_tracker_category", forbidden)

    rows = doctor._data_tracker_adapters(_tracker_cfg(adapter=None))
    doctor._render_tracker_adapters(rows)

    assert rows == []
    assert capsys.readouterr().out == ""


def test_doctor_tracker_row_for_a_disabled_plugin_is_information(monkeypatch, capsys):
    _with_test_manifest(monkeypatch)

    rows = doctor._data_tracker_adapters(_tracker_cfg())
    doctor._render_tracker_adapters(rows)
    out = capsys.readouterr().out

    (row,) = rows
    assert (row["hive"], row["scope"], row["state"], row["severity"], row["rule"]) == (
        "github/octo/widgets",
        "public",
        "disabled",
        "info",
        "R6",
    )
    assert (
        "# Tracker adapters" in out
        and "github/octo/widgets [public] tracker-github: disabled" in out
    )


def test_doctor_tracker_row_for_a_ready_store_names_repository_and_operations(monkeypatch):
    _with_test_manifest(monkeypatch)
    plugins = {"tracker-github": {"enabled": True, "read": {"issues": {"enabled": True}}}}

    (row,) = doctor._data_tracker_adapters(_tracker_cfg(plugins=plugins))

    assert (row["state"], row["severity"], row["project"]) == ("ready", "info", "octo/widgets")
    assert row["operations"] == ["issues.read"]


def test_doctor_tracker_rows_skip_hq_and_never_leak_a_credential(monkeypatch):
    monkeypatch.setenv("GH_TOKEN", _TRACKER_TOKEN)
    monkeypatch.setenv("GITHUB_TOKEN", _TRACKER_TOKEN)
    _with_test_manifest(monkeypatch)
    plugins = {"tracker-github": {"enabled": True}}

    assert doctor._data_tracker_adapters(_tracker_cfg(plugins=plugins, kind="hq")) == []
    rows = doctor._data_tracker_adapters(_tracker_cfg(plugins=plugins))
    assert rows and _TRACKER_TOKEN not in json.dumps(rows)


def test_doctor_payload_tracker_section_is_always_present_and_empty_for_an_unbound_fleet(
    hive,  # noqa: F811
    fakebd,  # noqa: F811
):
    assert doctor.doctor_payload()["tracker_adapters"] == []


# ---- intake holds (bh-eo8br) ---------------------------------------------------------------


def _hold_cfg(tmp_path, *, adapter="tracker-github", checkout=True) -> dict:
    cfg = _tracker_cfg(adapter=adapter)
    cfg["managed_repos"][0]["path"] = str(tmp_path)
    if checkout:
        tmp_path.mkdir(exist_ok=True)
    return cfg


def _finding(kind, report="w-1", gate=""):
    from beadhive.modules.intake import HoldFinding, HoldFindingKind

    return HoldFinding(HoldFindingKind(kind), report, gate, f"{kind} detail")


def test_intake_holds_sweep_reads_only_hives_that_bind_a_tracker_adapter(
    monkeypatch, tmp_path
) -> None:
    from beadhive import intake_services

    swept: list[Path] = []

    def sweep(directory, **kwargs):
        from beadhive.modules.intake import HoldSweep

        swept.append(directory)
        return HoldSweep((_finding("missing"),))

    monkeypatch.setattr(intake_services, "sweep_holds", sweep)
    monkeypatch.setattr(doctor.registry, "hive_dir", lambda entry: Path(entry["path"]))

    assert doctor._data_intake_holds(_hold_cfg(tmp_path / "unbound", adapter=None)) == []
    assert doctor._data_intake_holds(_hold_cfg(tmp_path / "uncloned", checkout=False)) == []
    assert swept == []  # an unbound or uncloned hive costs nothing: no bd read at all
    rows = doctor._data_intake_holds(_hold_cfg(tmp_path))

    assert swept == [tmp_path]
    assert [(r["hive"], r["kind"], r["report"], r["repairable"]) for r in rows] == [
        ("github/octo/widgets", "missing", "w-1", True)
    ]


def test_the_hold_sweep_never_needs_the_beads_service(monkeypatch, tmp_path) -> None:
    """bh-9o12j: under the default ``api`` route with no service running, doctor's read-only
    sweep reads on the bd CLI instead of failing the whole run on the thing it diagnoses."""
    from beadhive import intake_beads, intake_services

    class Routes:
        def issue_list(self, **kwargs):
            return []

        def gate_list(self, **kwargs):
            return []

    def no_service(main, entry):
        raise AssertionError("the diagnostic must not resolve a Beads session")

    monkeypatch.setattr(intake_beads, "session_factory", no_service)
    monkeypatch.setattr(intake_services.bd_cli, "routes", lambda directory: Routes())
    monkeypatch.setattr(doctor.registry, "hive_dir", lambda entry: Path(entry["path"]))

    assert doctor._data_intake_holds(_hold_cfg(tmp_path)) == []


def test_each_finding_carries_the_exact_command_that_fixes_it(
    monkeypatch, tmp_path, capsys
) -> None:
    from beadhive import intake_services
    from beadhive.modules.intake import HoldSweep

    findings = (
        _finding("missing", "w-1"),
        _finding("unresolved", "w-2", "w-g2"),
        _finding("orphaned", "", "w-g3"),
    )
    monkeypatch.setattr(intake_services, "sweep_holds", lambda d, **kw: HoldSweep(findings))
    monkeypatch.setattr(doctor.registry, "hive_dir", lambda entry: Path(entry["path"]))

    rows = doctor._data_intake_holds(_hold_cfg(tmp_path))
    doctor._render_intake_holds(rows)

    fixes = [r["remediation"] for r in rows]
    assert fixes[0].startswith("bh -r github/octo/widgets bd gate create --blocks w-1 --type human")
    assert "intake-hold: external report, never work" in fixes[0]
    assert fixes[1] == "bh -r github/octo/widgets bd gate resolve w-g2"
    assert fixes[2].startswith("bh -r github/octo/widgets bd show w-g3")
    assert [r["repairable"] for r in rows] == [True, True, False]
    out = capsys.readouterr().out
    assert "# Intake holds (3)" in out and "missing — missing detail" in out and "fix: bh -r" in out


def test_an_unbound_fleet_renders_nothing_and_the_payload_section_is_empty(
    capsys,
    hive,  # noqa: F811
    fakebd,  # noqa: F811
) -> None:
    doctor._render_intake_holds([])

    assert capsys.readouterr().out == ""
    assert doctor.doctor_payload()["intake_holds"] == []


# ---- intake report end states (bh-cd03d, bh-c0x0i, bh-qwv0t) --------------------------------


def _end_state_patches(monkeypatch, *, strays=(), call=None):
    from beadhive import intake_services
    from beadhive.modules.intake import DeliverySweep

    calls: list[dict] = []

    def outbox_call(cfg, entry, directory, run, **kwargs):
        calls.append(kwargs)
        return call if call is not None else intake_services.OutboxCall(1, "off", "outbox_disabled")

    monkeypatch.setattr(intake_services, "sweep_delivery", lambda d, **kw: DeliverySweep(strays))
    monkeypatch.setattr(intake_services, "outbox_call", outbox_call)
    monkeypatch.setattr(doctor.registry, "hive_dir", lambda entry: Path(entry["path"]))
    return calls


def test_end_state_findings_are_quiet_when_the_outbox_or_tracker_is_off(
    monkeypatch, tmp_path
) -> None:
    calls = _end_state_patches(monkeypatch)

    assert doctor._data_intake_reports(_hold_cfg(tmp_path)) == []
    assert doctor._data_intake_reports(_hold_cfg(tmp_path / "unbound", adapter=None)) == []
    assert len(calls) == 1  # an unbound hive makes no call at all
    assert calls[0]["cli_only"] is True


def test_end_state_findings_name_each_state_and_its_repair(monkeypatch, tmp_path, capsys) -> None:
    from beadhive import intake_services
    from beadhive.modules.intake import (
        ClosedOpenIssue,
        EndStateFindings,
        NotificationBehind,
        StrayDelivery,
    )

    found = EndStateFindings(
        closed_open=(
            ClosedOpenIssue("w-1", "https://x/1", "backfill-close", "released"),
            ClosedOpenIssue("w-2", "https://x/2", "outbox draft"),
            ClosedOpenIssue("w-3", "https://x/3", "outbox send", pending="ob-1"),
        ),
        behind=(NotificationBehind("w-4", "merged", "", "ob-9"),),
        listed=True,
    )
    _end_state_patches(
        monkeypatch,
        strays=(StrayDelivery("w-5", "pending"),),
        call=intake_services.OutboxCall(0, value=found),
    )

    rows = doctor._data_intake_reports(_hold_cfg(tmp_path))
    doctor._render_intake_reports(rows)

    assert [(r["kind"], r["report"]) for r in rows] == [
        ("stray_delivery", "w-5"),
        ("closed_open_issue", "w-1"),
        ("closed_open_issue", "w-2"),
        ("closed_open_issue", "w-3"),
        ("notification_behind", "w-4"),
    ]
    fixes = {r["report"]: r["remediation"] for r in rows}
    assert "work delivery sweep --repair" in fixes["w-5"]
    assert "backfill-close --dry-run" in fixes["w-1"]
    assert "work outbox draft w-2" in fixes["w-2"]
    assert "ob-1" in fixes["w-3"]
    assert "ob-9" in rows[-1]["detail"] and rows[-1]["notified"] == ""
    out = capsys.readouterr().out
    assert "# Intake report end states (5)" in out and "fix: " in out


def test_a_failed_issue_listing_is_one_row_never_a_guess(monkeypatch, tmp_path) -> None:
    from beadhive import intake_services

    _end_state_patches(
        monkeypatch,
        call=intake_services.OutboxCall(1, "the issue listing failed: X", "tracker_error"),
    )
    (row,) = doctor._data_intake_reports(_hold_cfg(tmp_path))
    assert row["kind"] == "issue_listing_failed"


def test_the_payload_end_state_section_is_empty_for_an_unbound_fleet(hive, fakebd) -> None:  # noqa: F811
    doctor._render_intake_reports([])
    assert doctor.doctor_payload()["intake_reports"] == []
