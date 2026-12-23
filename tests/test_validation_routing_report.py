"""`bh doctor`'s validation routing section (bh-dc5ova): the routing table and every inert note.

Fixture configs only: no hive, network or git.  Every credential-shaped value is a planted dummy.
"""

from __future__ import annotations

import copy
from pathlib import Path

import pytest

from beadhive import config, doctor
from beadhive import config_validate as cv
from beadhive.bootstrap import validation_routing_report as report
from beadhive.modules.config import contracts as config_contracts

DIGEST = "a" * 64
ROOT_PIN = "b" * 64
IDENTITY = (
    "https://github.com/example/example/.github/workflows/validate-dispatch.yml@refs/heads/main"
)


def _gh(name="gh-actions", **fields) -> dict:
    return {"name": name, "type": "gh-actions", "repository": "example/example", **fields}


def _local(name="factory-local", **fields) -> dict:
    return {"name": name, "type": "local", **fields}


def _trust(**fields) -> dict:
    return {"type": "gh-actions", **fields}


def _routing_report(cfg, host=None, **kw) -> dict:
    """The doctor's wiring: the config checks' findings handed to the edge."""
    return report.routing_report(
        cfg,
        host,
        problems=[p["message"] for p in cv.validation_routing_problems(cfg, host=host)],
        notes=cv.validation_routing_notes(cfg, host=host),
        **kw,
    )


def _cfg(work: dict, *hives: dict) -> dict:
    return {
        "schema_version": config_contracts.SCHEMA_VERSION,
        "work": copy.deepcopy(work),
        "managed_repos": list(hives),
    }


FULL = {
    "validation_routing": {
        "enabled": True,
        "backends": [
            _gh(
                dispatch="main-with-input",
                accepts={"keys": ["docs", "unit"]},
                shards={"unit": 4},
                max_parallel=6,
            ),
            _local(),
        ],
    },
    "validation_trust": {
        "gh-actions": _trust(
            mode="shadow",
            accept_keys=["docs"],
            validator_digests=[DIGEST],
            pins={"identity": IDENTITY, "trusted_root_sha256": ROOT_PIN},
        ),
        "ghost": _trust(mode="shadow"),
    },
}


def test_off_and_unconfigured_is_silent(capsys):
    data = _routing_report(_cfg({}), {})
    assert data == {"configured": False, "scopes": [], "problems": [], "notes": []}
    report.render(print, {**data, "shadow": []})
    assert capsys.readouterr().out == ""


def test_the_table_lists_every_entry_in_priority_order_with_its_trust(tmp_path):
    data = _routing_report(_cfg(FULL), {}, home=tmp_path)
    (scope,) = data["scopes"]
    assert scope["scope"] == "work" and scope["enabled"] is True
    gh, local = scope["backends"]
    assert (gh["name"], gh["type"], gh["dispatch"]) == (
        "gh-actions",
        "gh-actions",
        "main-with-input",
    )
    assert (
        gh["keys"] == ["docs", "unit"] and gh["shards"] == {"unit": 4} and gh["max_parallel"] == 6
    )
    assert gh["trust"] == {
        "configured": True,
        "type_matches": True,
        "mode": "shadow",
        "accept_at": [],
        "accept_keys": ["docs"],
        "validator_digests": 1,
        "trusted_root": "missing",
    }
    assert local["name"] == "factory-local" and local["trust"] is None and local["keys"] is None


def test_an_installed_trusted_root_is_reported_as_installed(tmp_path):
    from beadhive.bootstrap.attested_validation import trusted_root_path

    path = trusted_root_path(ROOT_PIN, home=tmp_path)
    path.parent.mkdir(parents=True)
    path.write_text("{}\n")
    (scope,) = _routing_report(_cfg(FULL), {}, home=tmp_path)["scopes"]
    assert scope["backends"][0]["trust"]["trusted_root"] == "installed"


def test_every_inert_note_is_shown_with_its_scope():
    cfg = _cfg(
        FULL,
        {"repo": "lax", "prefix": "lx", "work": {"validation": "loose"}},
    )
    cfg["work"]["validation_trust"]["gh-actions"].update(mode="accept", accept_at=["submit"])
    data = _routing_report(cfg, {})
    assert data["problems"] == []
    notes = "\n".join(data["notes"])
    assert "work.validation_trust.ghost is inert here" in notes  # an unrouted trust name
    assert "work.validation_trust.gh-actions (mode accept) is inert here" in notes  # OD1 = A
    assert "managed_repos[0] (lx)" in notes and "work.validation is loose" in notes


def test_a_refusal_is_listed_as_a_problem_not_a_note():
    cfg = _cfg(
        {
            "validation_routing": {
                "enabled": True,
                "backends": [_local(), _local("factory-local")],
            },
        }
    )
    data = _routing_report(cfg, {})
    assert data["scopes"][0]["valid"] is False
    assert data["configured"] is True


def test_a_candidate_ref_entry_not_named_gh_actions_is_flagged_as_failing_closed():
    work = {
        "validation_routing": {
            "enabled": True,
            "backends": [_gh("gh-one"), _local()],
        }
    }
    (scope,) = _routing_report(_cfg(work), {})["scopes"]
    (warning,) = scope["warnings"]
    assert "'gh-one'" in warning and "not named 'gh-actions'" in warning
    assert "runs locally (fails closed)" in warning and "--backend" in warning


def test_a_main_with_input_entry_of_any_name_is_not_flagged():
    """bh-gbbdbz: validate-dispatch.yml writes every verdict with the entry's name."""
    work = {
        "validation_routing": {
            "enabled": True,
            "backends": [_gh("gh-one", dispatch="main-with-input"), _local()],
        }
    }
    (scope,) = _routing_report(_cfg(work), {})["scopes"]
    assert scope["warnings"] == []


def test_a_token_ref_is_flagged_as_unhealthy_because_fnox_is_not_wired():
    work = {
        "validation_routing": {
            "enabled": True,
            "fnox_config": "/etc/fnox.toml",
            "backends": [_gh(token_ref="fnox:ci/GH_TOKEN"), _local()],
        }
    }
    (scope,) = _routing_report(_cfg(work), {})["scopes"]
    assert any("fnox resolution is not wired" in w for w in scope["warnings"])


def test_a_host_turning_routing_off_shows_off():
    data = _routing_report(_cfg(FULL), {"work": {"validation_routing": {"enabled": False}}})
    assert data["scopes"][0]["enabled"] is False
    assert data["notes"] == []  # a hive with routing off routes nothing, so it has no notes


def test_a_hive_overlay_gets_its_own_effective_table():
    cfg = _cfg(
        FULL,
        {
            "repo": "narrow",
            "prefix": "nw",
            "work": {"validation_routing": {"backends": [_local()]}},
        },
    )
    scopes = _routing_report(cfg, {})["scopes"]
    assert [s["scope"] for s in scopes] == ["work", "managed_repos[0] (nw)"]
    assert [b["name"] for b in scopes[1]["backends"]] == ["factory-local"]


def test_render_prints_the_table_every_note_and_the_shadow_summary():
    cfg = _cfg(FULL)
    data = _routing_report(cfg, {})
    data["shadow"] = [
        {
            "hive": "github/o/r",
            "pairs": 3,
            "skipped": 0,
            "keys": [
                {
                    "entry": "gh-actions",
                    "key": "docs",
                    "agree": 2,
                    "disagree": 0,
                    "contradicted_green": 1,
                    "unverified": 2,
                    "unverified_by": {"fence": 2},
                    "pending": 0,
                }
            ],
            "contradicted_green": [
                {"entry": "gh-actions", "key": "docs", "tree": "a" * 40, "cmd_hash": "0" * 16}
            ],
        }
    ]
    lines: list[str] = []
    report.render(lines.append, data)
    out = "\n".join(lines)
    assert "# Validation routing" in out
    assert "1. gh-actions (gh-actions, main-with-input)" in out
    assert "2. factory-local (local, in-process)" in out
    assert "trust: shadow, accept_at [], accept_keys ['docs']" in out
    assert "• inert: `work`: work.validation_trust.ghost is inert here" in out
    assert "gh-actions/docs: agree 2, disagree 0, contradicted green 1" in out
    assert "unverified 2 (first failed check: fence 2), pending 0" in out
    assert "✗ contradicted green: gh-actions/docs tree " in out


def test_the_doctor_payload_builder_carries_the_section(monkeypatch):
    monkeypatch.setattr(config, "load_host", lambda: {})
    data = doctor._data_validation_routing(_cfg(FULL))
    assert data["configured"] is True and data["shadow"] == [] and data["capacity_skips"] == []
    assert len(data["notes"]) == 1
    lines: list[str] = []
    monkeypatch.setattr(doctor.typer, "echo", lambda text="": lines.append(text))
    doctor._render_validation_routing(data)
    assert any("Validation routing" in line for line in lines)


def test_the_doctor_section_shows_a_hives_last_capacity_skip(tmp_path, monkeypatch):
    """bh-g4rj8t: a capacity skip the router recorded in a hive's route ledger is one line of
    ``bh doctor --section validation_routing`` (a fake hive under ``tmp_path``; no real ledger)."""
    from beadhive import private_paths, registry
    from beadhive.modules.work.application.route_ledger import RouteLedger

    hive = tmp_path / "hive"
    hive.mkdir()
    monkeypatch.setattr(private_paths, "git_private_root", lambda h: Path(h) / ".git" / "bh")
    monkeypatch.setattr(registry, "hive_dir", lambda entry: hive)
    ledger = RouteLedger(hive / ".git" / "bh" / "validation" / "routes", now=lambda: 0.0)
    ledger.record_capacity_skip(
        "gh-actions", "gh-actions: at capacity 17/17 (the key needs 3)", key="unit"
    )
    cfg = _cfg(FULL, {"provider": "github", "org": "acme", "repo": "widget", "prefix": "wid"})
    # The section's data is the routing report plus these (``_data_validation_routing``).
    data = {**_routing_report(cfg, {}), "shadow": [], "capacity_skips": None}
    data["capacity_skips"] = doctor._data_capacity_skips(cfg)
    assert data["capacity_skips"] == [
        {
            "hive": "github/acme/widget",
            "skips": [
                {
                    "entry": "gh-actions",
                    "reason": "gh-actions: at capacity 17/17 (the key needs 3)",
                    "key": "unit",
                    "at": "1970-01-01T00:00:00+00:00",
                }
            ],
        }
    ]
    lines: list[str] = []
    monkeypatch.setattr(doctor.typer, "echo", lambda text="": lines.append(text))
    doctor._render_validation_routing(data)
    assert (
        "  last capacity skip, github/acme/widget: gh-actions: at capacity 17/17 "
        "(the key needs 3) (key unit, 1970-01-01T00:00:00+00:00)"
    ) in lines


def test_a_hive_with_no_capacity_skip_adds_nothing(tmp_path):
    assert report.capacity_skips_for_root(tmp_path / "validation") == []
    assert report.capacity_skips_for_root(None) == []


@pytest.mark.parametrize("cfg", [_cfg({}), {}])
def test_an_unconfigured_doctor_section_renders_nothing(cfg, monkeypatch):
    monkeypatch.setattr(config, "load_host", lambda: {})
    lines: list[str] = []
    monkeypatch.setattr(doctor.typer, "echo", lambda text="": lines.append(text))
    doctor._render_validation_routing(doctor._data_validation_routing(cfg))
    assert lines == []


@pytest.mark.parametrize(
    ("branches", "flagged"), [('["validate/**"]', True), ('["bh/validate/**"]', False)]
)
def test_doctor_flags_a_hive_whose_validate_trigger_misses_the_ref_base(
    tmp_path, monkeypatch, branches, flagged
):
    """bh-am7yv4: a hive with the lane on whose local validate.yml push trigger does not cover
    the effective ref_base is a doctor problem carrying the one-line fix."""
    from beadhive import registry

    workflow = tmp_path / ".github" / "workflows" / "validate.yml"
    workflow.parent.mkdir(parents=True)
    workflow.write_text(f"on:\n  push:\n    branches: {branches}\n", encoding="utf-8")
    monkeypatch.setattr(registry, "hive_dir", lambda entry: tmp_path)
    remote = {"enabled": True, "repository": "example/example", "keys": ["docs"]}
    hive = {"provider": "github", "org": "acme", "repo": "widget", "prefix": "wid"}
    hive["work"] = {"validation_remote": remote}
    cfg = _cfg({}, hive)
    found = doctor._validate_trigger_problems(cfg, {})
    if not flagged:
        assert found == []
        return
    (problem,) = found
    assert problem.startswith("`github/acme/widget`: .github/workflows/validate.yml")
    assert "refs/heads/bh/validate/" in problem
    assert 'set its on.push.branches to ["bh/validate/**"]' in problem
    # The doctor section lists it with the config checks' own problems.
    data = report.routing_report(cfg, {}, problems=found)
    assert data["configured"] is True and data["problems"] == found


# ---- trust ADR Amendment RR: the remote-red policy in the doctor section -------------------------


def test_the_remote_red_policy_is_shown_only_when_set_and_an_inert_one_is_noted(capsys):
    cfg = _cfg(FULL)
    cfg["work"]["validation_trust"]["gh-actions"].update(
        on_remote_red="local", on_remote_red_keys={"docs": "fail", "stateful": "fail"}
    )
    cfg["work"]["validation_trust"]["ghost"].update(on_remote_red="fail")
    data = _routing_report(cfg, {})
    (scope,) = data["scopes"]
    trust = scope["backends"][0]["trust"]
    assert trust["on_remote_red"] == "local"
    assert trust["on_remote_red_keys"] == {"docs": "fail", "stateful": "fail"}
    notes = "\n".join(data["notes"])
    # gh-actions is in mode shadow and ghost is off: neither accepts at a gate column.
    assert "work.validation_trust.gh-actions sets on_remote_red fail but accepts" in notes
    assert "work.validation_trust.ghost sets on_remote_red fail but accepts" in notes
    report.render(print, {**data, "shadow": []})
    out = capsys.readouterr().out
    assert "on_remote_red local (per key: docs fail, stateful fail)" in out
    assert "• inert: work.validation_trust.ghost sets on_remote_red fail" in out
    # The default row is what it was.
    (plain,) = _routing_report(_cfg(FULL), {})["scopes"]
    assert "on_remote_red" not in plain["backends"][0]["trust"]
