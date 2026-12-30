"""bh-3n5p1h: publishing a new fleet key checks the live readers' own versions."""

from __future__ import annotations

import pytest

from beadhive import fleet_reader_guard as guard

MODE = guard.MODE_ENV


def _readers(*pairs):
    return lambda: list(pairs)


def test_reader_below_a_known_minimum_is_refused():
    verdict = guard.check(
        "work.state_push",
        publisher="0.44.3",
        readers=_readers(("unit dev.beadhive.heartbeat.plist", "0.42.5"), ("frame f1", "0.44.3")),
        environ={},
    )
    assert verdict.refusal is not None
    assert "dev.beadhive.heartbeat.plist on 0.42.5" in verdict.refusal
    assert "0.42.6" in verdict.refusal and "frame f1" not in verdict.refusal


def test_warn_mode_publishes_with_a_warning_and_off_skips():
    readers = _readers(("process heartbeat-beat", "0.42.5"))
    warned = guard.check(
        "work.state_push", publisher="0.44.3", readers=readers, environ={MODE: "warn"}
    )
    assert warned.refusal is None and "0.42.5" in warned.warnings[0]
    off = guard.check("work.state_push", publisher="0.44.3", readers=readers, environ={MODE: "off"})
    assert off == guard.Verdict(None, ())


def test_unknown_reader_versions_are_never_a_refusal():
    verdict = guard.check(
        "work.state_push",
        publisher="0.44.3",
        readers=_readers(("fleet frames", None), ("frame f2", "garbage")),
        environ={},
    )
    assert verdict == guard.Verdict(None, ())


def test_unlisted_key_warns_about_readers_older_than_the_publisher():
    readers = _readers(("frame f1", "0.44.2"), ("frame f2", "0.44.3"))
    verdict = guard.check("work.brand_new", publisher="0.44.3", readers=readers, environ={})
    assert verdict.refusal is None
    (warning,) = verdict.warnings
    assert "frame f1 on 0.44.2" in warning and "frame f2" not in warning


def test_minimum_matches_the_longest_prefix(monkeypatch):
    monkeypatch.setitem(guard.KEY_MIN_READER, "work", "0.10.0")
    assert guard.minimum_for("work.state_push") == "0.42.6"
    assert guard.minimum_for("work.other") == "0.10.0"
    assert guard.minimum_for("hq.route") is None


@pytest.fixture
def stale_unit(monkeypatch):
    monkeypatch.delenv(MODE, raising=False)
    monkeypatch.setattr(guard, "fleet_readers", lambda: [])
    monkeypatch.setattr(
        guard, "local_readers", lambda: [("unit dev.beadhive.heartbeat.plist", "0.42.5")]
    )


def test_preflight_refuses_a_new_key_for_a_stale_local_unit(stale_unit):
    refusal, warnings = guard.preflight("work.state_push", "background")
    assert refusal is not None and "dev.beadhive.heartbeat.plist" in refusal
    assert warnings == []
    # A per-hive override reads the same key.
    assert guard.preflight("hives.bh.work.state_push", "sync")[0] is not None


def test_preflight_checks_every_leaf_of_a_mapping_value(monkeypatch, stale_unit):
    monkeypatch.setenv(MODE, "warn")
    refusal, warnings = guard.preflight("work", {"state_push": "background", "x": {"y": 1}})
    assert refusal is None and len(warnings) == 2


def test_preflight_off_reads_no_readers(monkeypatch):
    monkeypatch.setenv(MODE, "off")
    monkeypatch.setattr(guard, "local_readers", lambda: pytest.fail("off reads nothing"))
    assert guard.preflight("work.state_push", "sync") == (None, [])


def test_cli_preflight_refuses_a_new_fleet_key(monkeypatch, stale_unit, capsys):
    import typer

    from beadhive import cli

    monkeypatch.setattr(cli, "_fleet_key_exists", lambda _key: False)
    with pytest.raises(typer.Exit) as exited:
        cli._fleet_reader_preflight("work.state_push", "background", False, "fleet")
    assert exited.value.exit_code == 1
    assert "dev.beadhive.heartbeat.plist on 0.42.5" in capsys.readouterr().err
    # Host scope, and a key the fleet document already has, never run it.
    monkeypatch.setattr(guard, "local_readers", lambda: pytest.fail("not new to the fleet"))
    cli._fleet_reader_preflight("work.state_push", "background", False, "host")
    monkeypatch.setattr(cli, "_fleet_key_exists", lambda _key: True)
    cli._fleet_reader_preflight("work.state_push", "background", False, "fleet")


def test_setting_an_existing_parent_cannot_carry_a_new_key_past_the_guard(
    monkeypatch, stale_unit, capsys
):
    """Review repro: the fleet document holds only ``work.max_commits``; setting ``work`` to a
    mapping that adds ``state_push`` must be refused like setting the leaf itself."""
    import typer

    from beadhive import cli

    present = {"work", "work.max_commits"}
    monkeypatch.setattr(cli, "_fleet_key_exists", lambda key: key in present)
    raw = '{"max_commits": 9, "state_push": "background"}'
    with pytest.raises(typer.Exit) as exited:
        cli._fleet_reader_preflight("work", raw, True, "fleet")
    assert exited.value.exit_code == 1
    err = capsys.readouterr().err
    assert "work.state_push" in err and "dev.beadhive.heartbeat.plist on 0.42.5" in err
    # Only leaves already present: nothing new, nothing read.
    monkeypatch.setattr(guard, "local_readers", lambda: pytest.fail("nothing new"))
    cli._fleet_reader_preflight("work", '{"max_commits": 9}', True, "fleet")


_SWITCHES = guard.switches  # the real one; the root conftest stubs it per test
_FLEET_READERS = guard.fleet_readers  # the real one; the root conftest stubs it per test


def test_fleet_readers_read_each_frames_attested_release(monkeypatch):
    from beadhive import local_only_rollout

    state = {
        "frames": {
            "f1": {"active": {"receipt": {}}, "candidate": None},
            "f2": {"active": {"receipt": {"lease": {"release": {"id": "0.42.5"}}}}},
        }
    }
    evidence = {("f1", "active"): "0.44.3"}
    monkeypatch.setattr(local_only_rollout, "measured_frames", lambda: (state, evidence))
    assert _FLEET_READERS() == [("frame f1 (active)", "0.44.3"), ("frame f2 (active)", "0.42.5")]
    monkeypatch.setattr(local_only_rollout, "measured_frames", lambda: None)
    assert _FLEET_READERS() == []

    def unreadable():
        raise RuntimeError("authority unreadable")

    monkeypatch.setattr(local_only_rollout, "measured_frames", unreadable)
    assert _FLEET_READERS() == [("fleet frames", None)]


# ---- the switch rule (host runtime ADR Decision 12) and the 0.45.0 keys

NONCE = "0123456789abcdef0123456789abcdef"


def _home(tmp_path, state, *, reason=None, current="2.0.0", attempt=1):
    home = tmp_path / "bh-home"
    home.mkdir()
    (home / "current").symlink_to(f"releases/{current}")
    rec = {
        "format": 1,
        "nonce": NONCE,
        "from": "1.0.0",
        "to": "2.0.0",
        "started_at": "2026-12-04T19:40:00Z",
        "gate_s": 600,
        "attempt": {"n": attempt, "ready": "ready" if attempt else None},
        "failures": 0,
        "state": state,
        "reason": reason,
    }
    if state == "held":
        rec["held_since"] = "2026-12-04T19:50:00Z"
    if state == "confirmed":
        (home / "previous").symlink_to("releases/1.0.0")
    import json

    (home / "switch.json").write_text(json.dumps(rec))
    return home


@pytest.mark.parametrize(("state", "reason"), [("pending", None), ("held", "gate-timeout")])
def test_pending_or_held_switch_is_reported(tmp_path, state, reason, monkeypatch):
    monkeypatch.setattr(guard, "_label", lambda: "this host")
    found = guard.local_switches(_home(tmp_path, state, reason=reason))
    assert [(s.frame, s.state, s.detail.split(" (")[0]) for s in found] == [
        ("this host", state, "1.0.0 -> 2.0.0")
    ]


def test_settled_records_are_not_reported(tmp_path):
    confirmed = tmp_path / "c"
    confirmed.mkdir()
    aborted = tmp_path / "d"
    aborted.mkdir()
    assert guard.local_switches(_home(confirmed, "confirmed")) == []
    rolled = _home(aborted, "rolled-back", reason="aborted", current="1.0.0", attempt=0)
    assert guard.local_switches(rolled) == []
    assert guard.local_switches(tmp_path / "nowhere") == []


def test_unreadable_record_fails_closed(tmp_path):
    home = tmp_path / "h"
    home.mkdir()
    (home / "switch.json").write_text("{not json")
    (found,) = guard.local_switches(home)
    assert found.state == "unreadable"


def test_refusal_names_the_frame_the_exits_and_the_escape():
    held = [guard.Switch("frame f1", "held", "1.0.0 -> 2.0.0 (gate-timeout)")]
    refusal, warnings = guard.switch_refusal(held, environ={})
    assert warnings == []
    for text in (
        "frame f1",
        "held",
        "bh host runtime confirm",
        "bh host runtime rollback",
        f"{MODE}=warn",
        "fleet-wide",
    ):
        assert text in refusal
    warned, warnings = guard.switch_refusal(held, environ={MODE: "warn"})
    assert warned is None and "frame f1" in warnings[0]
    assert guard.switch_refusal(held, environ={MODE: "off"}) == (None, [])
    assert guard.switch_refusal([], environ={}) == (None, [])


def test_preflight_refuses_a_new_key_while_a_switch_is_held(monkeypatch):
    monkeypatch.delenv(MODE, raising=False)
    monkeypatch.setattr(guard, "local_readers", lambda: [])
    monkeypatch.setattr(guard, "fleet_readers", lambda: [])
    monkeypatch.setattr(guard, "switches", lambda: [guard.Switch("frame f1", "held", "a -> b")])
    refusal, _ = guard.preflight("work.brand_new", 1)
    assert refusal is not None and "frame f1" in refusal
    # A key the fleet document already carries is not new: nothing to freeze.
    assert guard.preflight("work.brand_new", 1, exists=lambda _k: True) == (None, [])
    monkeypatch.setenv(MODE, "warn")
    refusal, warnings = guard.preflight("work.brand_new", 1)
    assert refusal is None and "frame f1" in warnings[0]


def test_switches_combines_this_host_and_the_rollout_reports(monkeypatch):
    local = guard.Switch("this host", "pending", "a -> b")
    other = guard.Switch("frame f2", "held", "a -> b")
    monkeypatch.setattr(guard, "local_switches", lambda: [local])
    monkeypatch.setattr(guard, "rollout_switches", lambda: [other])
    assert _SWITCHES() == [local, other]


@pytest.mark.parametrize(
    "key",
    [
        "hq.trust_profile",
        "hive.write_policy",
        "hive.sync.auto_push.enabled",
        "hives.bh.hive.sync.auto_pull.interval",
    ],
)
def test_new_keys_have_a_minimum_reader(key):
    readers = _readers(("frame f1", "0.44.4"), ("frame f2", "0.45.0"))
    verdict = guard.check(guard._schema_key(key), publisher="0.45.0", readers=readers, environ={})
    assert verdict.refusal is not None and "0.45.0 or newer" in verdict.refusal
    assert "frame f1 on 0.44.4" in verdict.refusal and "frame f2" not in verdict.refusal


# ---- row-specific recovery, frame label, end to end through default_home()


def _no_launcher(argv, **kwargs):
    import subprocess

    return subprocess.CompletedProcess(argv, 1, "", "no launcher")


def test_aborted_record_before_repair_fails_closed_with_its_own_advice(tmp_path):
    home = _home(tmp_path, "pending", current="1.0.0", attempt=0)
    (found,) = guard.local_switches(home, runner=_no_launcher)
    assert found.state == "pending"
    assert "never ran" in found.advice and "reconcile" in found.advice
    assert "bh host runtime confirm" not in found.advice
    refusal, _ = guard.switch_refusal([found], environ={})
    assert "reconcile" in refusal and "fleet-wide" in refusal


def test_inconsistent_row_says_to_point_current_back(tmp_path):
    home = _home(tmp_path, "pending", current="9.9.9")
    (found,) = guard.local_switches(home, runner=_no_launcher)
    assert "neither release" in found.advice and "by hand" in found.advice
    assert "the frame attests" not in found.advice


def test_unreadable_record_advice_is_the_freeze_recovery(tmp_path):
    home = tmp_path / "u"
    home.mkdir()
    (home / "switch.json").write_text("{not json")
    (found,) = guard.local_switches(home)
    assert "switch.json.bad" in found.advice


def test_end_to_end_through_default_home_and_the_real_switches(tmp_path, monkeypatch):
    monkeypatch.delenv(MODE, raising=False)
    monkeypatch.setattr(guard, "local_readers", lambda: [])
    monkeypatch.setattr(guard, "fleet_readers", lambda: [])
    monkeypatch.setattr(guard, "_label", lambda: "frame-9")
    home = _home(tmp_path, "held", reason="gate-timeout")
    monkeypatch.setenv("BH_HOME", str(home))
    monkeypatch.setattr(guard, "switches", _SWITCHES)
    refusal, _ = guard.preflight("hive.write_policy", "shared")
    assert refusal is not None and "frame-9: held 1.0.0 -> 2.0.0" in refusal
    assert "bh host runtime rollback" in refusal and f"{MODE}=warn" in refusal


# ---- value floors (bh-q2tud6): a widened value of an EXISTING key

_OLD_READERS = _readers(("frame f1", "0.44.4"), ("frame f2", "0.45.0"))


def _value_env(monkeypatch, readers, switches=()):
    monkeypatch.delenv(MODE, raising=False)
    monkeypatch.setattr(guard, "local_readers", lambda: [])
    monkeypatch.setattr(guard, "fleet_readers", readers)
    monkeypatch.setattr(guard, "switches", lambda: list(switches))


def _manual_now(key):
    return "manual"


def test_open_over_existing_manual_is_refused_below_the_floor(monkeypatch):
    key = "hq.admission_policy"  # fleet-only: a managed_repos entry has no hq override
    _value_env(monkeypatch, _OLD_READERS)
    refusal, _ = guard.preflight(key, "open", exists=lambda _k: True, current=_manual_now)
    assert refusal is not None
    assert "hq.admission_policy: open needs readers on 0.45.0" in refusal
    assert "frame f1 on 0.44.4" in refusal and "frame f2" not in refusal


def test_open_over_existing_manual_is_allowed_at_the_floor(monkeypatch):
    _value_env(monkeypatch, lambda: [("frame f2", "0.45.0"), ("frame f3", "0.46.0")])
    assert guard.preflight(
        "hq.admission_policy", "open", exists=lambda _k: True, current=_manual_now
    ) == (None, [])


def test_unchanged_or_unfloored_values_are_not_checked(monkeypatch):
    _value_env(monkeypatch, _OLD_READERS)
    monkeypatch.setattr(guard, "fleet_readers", lambda: pytest.fail("nothing widened"))
    same = guard.preflight(
        "hq.admission_policy", "open", exists=lambda _k: True, current=lambda _k: "open"
    )
    assert same == (None, [])
    manual = guard.preflight(
        "hq.admission_policy", "manual", exists=lambda _k: True, current=lambda _k: "open"
    )
    assert manual == (None, [])
    # Absent key set to manual: older readers accept it, so no new-key floor either.
    assert guard.preflight("hq.admission_policy", "manual") == (None, [])


def test_absent_key_set_to_open_is_floored(monkeypatch):
    _value_env(monkeypatch, _OLD_READERS)
    assert guard.preflight("hq.admission_policy", "open")[0] is not None


def test_value_floor_inside_a_mapping_value(monkeypatch):
    _value_env(monkeypatch, _OLD_READERS)
    refusal, _ = guard.preflight(
        "hq",
        {"admission_policy": "open"},
        exists=lambda _k: True,
        current=lambda k: "manual",
    )
    assert refusal is not None and "hq.admission_policy: open" in refusal


def test_switch_freeze_applies_to_a_value_floored_change(monkeypatch):
    held = [guard.Switch("frame f1", "held", "a -> b")]
    _value_env(monkeypatch, lambda: [("frame f2", "0.45.0")], held)
    refusal, _ = guard.preflight(
        "hq.admission_policy", "open", exists=lambda _k: True, current=_manual_now
    )
    assert refusal is not None and "frame f1" in refusal and "widened value" in refusal
    monkeypatch.setenv(MODE, "warn")
    refusal, warnings = guard.preflight(
        "hq.admission_policy", "open", exists=lambda _k: True, current=_manual_now
    )
    assert refusal is None and "frame f1" in warnings[0]


def test_value_floor_warn_and_off(monkeypatch):
    _value_env(monkeypatch, _OLD_READERS)
    monkeypatch.setenv(MODE, "warn")
    refusal, warnings = guard.preflight(
        "hq.admission_policy", "open", exists=lambda _k: True, current=_manual_now
    )
    assert refusal is None and "frame f1 on 0.44.4" in warnings[0] and f"{MODE}=warn" in warnings[0]
    monkeypatch.setenv(MODE, "off")
    assert guard.preflight(
        "hq.admission_policy", "open", exists=lambda _k: True, current=_manual_now
    ) == (None, [])


def test_cli_preflight_value_floor_reads_the_current_value(monkeypatch, capsys):
    import typer

    from beadhive import cli

    _value_env(monkeypatch, _OLD_READERS)
    monkeypatch.setattr(cli, "_fleet_key_exists", lambda _key: True)
    monkeypatch.setattr(cli, "_fleet_key_value", lambda _key: "manual")
    with pytest.raises(typer.Exit):
        cli._fleet_reader_preflight("hq.admission_policy", "open", False, "fleet")
    assert "needs readers on 0.45.0" in capsys.readouterr().err
    with pytest.raises(typer.Exit):  # the per-hive override form
        cli._fleet_reader_preflight("hives.bh.hq.admission_policy", "open", False, None)
    monkeypatch.setattr(cli, "_fleet_key_value", lambda _key: "open")
    cli._fleet_reader_preflight("hq.admission_policy", "open", False, "fleet")


def _accepted(schema: dict, root: dict, path: str, seen: frozenset, out: dict, info=None) -> None:
    """Fold every property path of ``schema`` into ``out[path] = {"types", "values"}``: the JSON
    types it accepts and its const/enum values (``None`` when unconstrained), through $ref and
    anyOf. ``managed_repos[]`` entry keys are reported without the list prefix, like the guard,
    and a mapping's ``additionalProperties`` under the name ``*``."""
    if "$ref" in schema:
        name = schema["$ref"].split("/")[-1]
        if (path, name) in seen:
            return
        _accepted(root["$defs"][name], root, path, seen | {(path, name)}, out, info)
        return
    here = out.setdefault(path, {"types": set(), "values": None})
    for branch in schema.get("anyOf", []):
        _accepted(branch, root, path, seen, out, info)
    if "type" in schema:
        kinds = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
        here["types"].update(kinds)
    for key in ("const", "enum"):
        if key in schema:
            vals = {schema[key]} if key == "const" else set(schema[key])
            here["values"] = (here["values"] or set()) | vals
    for name, child in (schema.get("properties") or {}).items():
        _accepted(child, root, f"{path}.{name}" if path else name, seen, out, info)
    extra = schema.get("additionalProperties")
    if isinstance(extra, dict) and extra and path:
        # A mapping keyed by a user-chosen name (``work.validation_trust.<entry-name>``): its
        # fields are reported under the generic segment ``*`` the guard reads names as (RR.7).
        _accepted(extra, root, f"{path}.*", seen, out, info)
    if isinstance(schema.get("items"), dict) and path == "managed_repos":
        _accepted(schema["items"], root, "", seen, out, info)


def _fold(schema: dict) -> dict:
    out: dict = {}
    _accepted(schema, schema, "", frozenset(), out)
    out.pop("", None)
    return out


@pytest.mark.reads_repo(paths=["src/beadhive/schemas/contracts/v*/artifacts/config-v1.schema.json"])
def test_every_widened_value_and_new_key_has_a_floor():
    """bh-q2tud6: diff the fleet config schema against a pinned v0.44.4 copy. An existing key
    that now accepts a value or type it did not (an enum member, null) needs a VALUE_MIN_READER
    entry for it; a key v0.44.4 did not have needs a KEY_MIN_READER floor (or a floored
    ancestor)."""
    import json
    from pathlib import Path

    from beadhive import config_partition

    root = Path(__file__).parent
    old = _fold(json.loads((root / "fixtures/config-schema-v0.44.4.json").read_text()))
    new_schema = json.loads(
        (
            root.parent / "src/beadhive/schemas/contracts/v2.0.0/artifacts/config-v1.schema.json"
        ).read_text()
    )
    new = _fold(new_schema)
    missing = []
    for path, now in sorted(new.items()):
        if config_partition.partition_of(path) == config_partition.HOST:
            continue
        before = old.get(path)
        if before is None:
            if guard.minimum_for(path) is None:
                missing.append(f"new key {path}")
            continue
        if before["values"] is not None:
            added = (now["values"] or set()) - before["values"]
            if now["values"] is None:
                added = {"<unconstrained>"}
        else:
            added = set()
        if "null" in now["types"] and "null" not in before["types"] and before["values"] is None:
            added = added | {None}
        if (
            before["values"] is not None
            and "null" in now["types"]
            and "null" not in before["types"]
        ):
            added = added | {None}
        for value in added:
            if value == "<unconstrained>":
                missing.append(f"{path} lost its value constraint")
            elif guard.value_minimum_for(path, value) is None:
                missing.append(f"widened value {path}: {value!r}")
    assert not missing, f"no minimum-reader floor recorded for: {missing}"


#: The last release's fleet config keys, folded by :func:`_fold` from the v0.54.5 config schema
#: (``git show v0.54.5:src/beadhive/schemas/contracts/v2.0.0/artifacts/config-v1.schema.json``).
LAST_RELEASE = "0.54.5"


@pytest.mark.reads_repo(paths=["src/beadhive/schemas/contracts/v*/artifacts/config-v1.schema.json"])
def test_every_key_new_since_the_last_release_has_a_floor_after_it():
    """A floored ancestor hides a missing floor from the v0.44.4 diff above: every field of a
    ``work.validation_trust`` entry resolves to the section's 0.49.0 (trust ADR Amendment RR,
    RR.7). Each key the last release's schema did not have must be floored past that release."""
    import json
    from pathlib import Path

    from beadhive import config_partition
    from beadhive.process_versions import older

    root = Path(__file__).parent
    before = set(json.loads((root / f"fixtures/config-keys-v{LAST_RELEASE}.json").read_text()))
    new = _fold(
        json.loads(
            (
                root.parent
                / "src/beadhive/schemas/contracts/v2.0.0/artifacts/config-v1.schema.json"
            ).read_text()
        )
    )
    missing = [
        f"{path} (floor {guard.minimum_for(path)})"
        for path in sorted(set(new) - before)
        if config_partition.partition_of(path) != config_partition.HOST
        and not older(LAST_RELEASE, guard.minimum_for(path))
    ]
    assert not missing, f"keys new since v{LAST_RELEASE} with no floor past it: {missing}"


def test_value_floor_covers_null_and_the_mapping_form(monkeypatch):
    assert guard.value_minimum_for("hq.admission_policy", None) == "0.45.0"
    assert guard.value_minimum_for("hq.admission_policy", "manual") is None
    assert guard.value_minimum_for("hq.admission_policy", True) is None
    assert guard.value_minimum_for("hq.admission_policy", ["open"]) is None
    _value_env(monkeypatch, _OLD_READERS)
    for exists in (lambda _k: False, lambda _k: True):  # absent, and present over manual
        refusal, _ = guard.preflight(
            "hq", {"admission_policy": None}, exists=exists, current=_manual_now
        )
        assert refusal is not None and "hq.admission_policy: null" in refusal
    # null over an existing null is not a change.
    assert guard.preflight(
        "hq", {"admission_policy": None}, exists=lambda _k: True, current=lambda _k: None
    ) == (None, [])


def test_keys_inside_list_entries_are_floored(monkeypatch):
    _value_env(monkeypatch, _OLD_READERS)
    entries = [{"prefix": "wid", "project_id": "pid-1", "hive": {"write_policy": "open"}}]
    refusal, _ = guard.preflight("managed_repos", entries)
    assert refusal is not None and "project_id needs readers on 0.45.0" in refusal
    only_hive = [{"prefix": "wid", "hive": {"write_policy": "open"}}]
    refusal, _ = guard.preflight("managed_repos", only_hive)
    assert refusal is not None and "hive.write_policy" in refusal
    # Ordinary entry keys are neither new nor floored: nothing is read.
    monkeypatch.setattr(guard, "fleet_readers", lambda: pytest.fail("nothing floored"))
    assert guard.preflight("managed_repos", [{"prefix": "wid", "kind": "personal"}]) == (None, [])
    assert guard.preflight("managed_repos", [], exists=lambda _k: True) == (None, [])
    assert guard._schema_key("managed_repos[].hive.write_policy") == "hive.write_policy"
    assert guard._schema_key("hives.bh.work.x") == "work.x"


def test_cli_set_of_managed_repos_json_is_guarded(monkeypatch, capsys):
    import typer

    from beadhive import cli

    _value_env(monkeypatch, _OLD_READERS)
    monkeypatch.setattr(cli, "_fleet_key_exists", lambda _key: True)
    raw = '[{"prefix": "wid", "project_id": "pid-1"}]'
    with pytest.raises(typer.Exit):
        cli._fleet_reader_preflight("managed_repos", raw, True, "fleet")
    assert "project_id needs readers on 0.45.0" in capsys.readouterr().err


def test_unrecorded_rollback_has_its_own_advice(tmp_path):
    home = _home(tmp_path, "pending", current="1.0.0", attempt=1)
    (found,) = guard.local_switches(home, runner=_no_launcher)
    assert "never ran" not in found.advice
    assert "went back to `from`" in found.advice and "reconcile" in found.advice


def test_label_survives_gethostname_failing(monkeypatch):
    import socket

    def boom():
        raise OSError("no hostname")

    monkeypatch.setattr(socket, "gethostname", boom)
    monkeypatch.setattr("beadhive.host.enrolled_frame_id", lambda: None)
    assert guard._label() == "this host"
    monkeypatch.setattr("beadhive.host.enrolled_frame_id", boom)
    assert guard._label() == "this host"


# ---- work.conflict.regenerate (bh-fyfgpg): a list of mappings needs two floor spellings

_REGENERATE_ENTRY = {
    "name": "contract-release",
    "kind": "generator",
    "paths": ["schemas/**"],
    "run": ["gen", "--write"],
    "check": ["gen", "--check"],
}


@pytest.mark.parametrize("key", ["work.conflict.regenerate", "work.conflict.regenerate[]"])
def test_regenerate_has_both_floor_spellings(key):
    assert guard.KEY_MIN_READER[key] == "0.54.6"
    assert guard.minimum_for(key) == "0.54.6"


@pytest.mark.parametrize(
    "key",
    ["work.conflict.regenerate", "work.conflict.regenerate[]", "work.conflict.regenerate[].run"],
)
def test_generic_key_leaves_the_regenerate_spellings_unchanged(key):
    # ``work.conflict`` is not a named-entry map, so the list spelling reaches its own floor.
    assert guard.generic_key(key) == key
    assert guard._schema_key(f"hives.bh.{key}") == key
    assert guard.minimum_for(guard._schema_key(f"hives.bh.{key}")) == "0.54.6"


@pytest.mark.parametrize(
    ("dotted", "value"),
    [
        # An entry's keys are walked as ``regenerate[].<field>``: only the ``[]`` floor sees them.
        ("hives.bh.work.conflict.regenerate", [_REGENERATE_ENTRY]),
        ("work.conflict.regenerate", [_REGENERATE_ENTRY]),
        # An empty list is checked as the bare key.
        ("hives.bh.work.conflict.regenerate", []),
        # Setting the parent mapping carries the key and its entries.
        ("hives.bh.work.conflict", {"regenerate": [_REGENERATE_ENTRY]}),
    ],
)
def test_regenerate_is_refused_below_its_floor(monkeypatch, dotted, value):
    _value_env(monkeypatch, lambda: [("frame f1", "0.54.5"), ("frame f2", "0.54.6")])
    refusal, _ = guard.preflight(dotted, value)
    assert refusal is not None and "needs readers on 0.54.6" in refusal
    assert "frame f1 on 0.54.5" in refusal and "frame f2" not in refusal


def test_regenerate_entry_keys_are_floored_by_the_list_spelling(monkeypatch):
    monkeypatch.delitem(guard.KEY_MIN_READER, "work.conflict.regenerate[]")
    assert guard.minimum_for("work.conflict.regenerate[].run") is None
    _value_env(monkeypatch, lambda: pytest.fail("no floored leaf, so no reader is read"))
    assert guard.preflight("hives.bh.work.conflict.regenerate", [_REGENERATE_ENTRY]) == (None, [])


def test_regenerate_is_published_once_every_reader_is_at_the_floor(monkeypatch):
    _value_env(monkeypatch, lambda: [("frame f1", "0.54.6"), ("frame f2", "0.55.0")])
    assert guard.preflight("hives.bh.work.conflict.regenerate", [_REGENERATE_ENTRY]) == (None, [])


# ---- trust ADR Amendment RR, RR.7: a trust field's path carries its entry's name ----------------


def test_a_trust_entry_name_is_read_as_the_generic_segment():
    assert guard.generic_key("work.validation_trust.gh-actions.on_remote_red") == (
        "work.validation_trust.*.on_remote_red"
    )
    assert guard.generic_key("work.validation_trust.x.on_remote_red_keys.stateful") == (
        "work.validation_trust.*.on_remote_red_keys.stateful"
    )
    assert guard.generic_key("work.validation_trust") == "work.validation_trust"
    assert guard.generic_key("work.validation_trusted.x") == "work.validation_trusted.x"
    assert guard.generic_key("work.state_push") == "work.state_push"
    assert guard._schema_key("work.validation_trust.gh-actions.on_remote_red") == (
        "work.validation_trust.*.on_remote_red"
    )


@pytest.mark.parametrize(
    "key",
    [
        "work.validation_trust.gh-actions.on_remote_red",
        "work.validation_trust.other-entry.on_remote_red_keys",
        "work.validation_trust.gh-actions.on_remote_red_keys.stateful",
    ],
)
def test_the_remote_red_fields_have_their_floor_under_any_entry_name(key):
    assert guard.minimum_for(key) == "0.54.6"
    # The entry's older fields keep the section's floor.
    assert guard.minimum_for("work.validation_trust.gh-actions.mode") == "0.49.0"


@pytest.mark.parametrize(
    ("dotted", "value"),
    [
        ("work.validation_trust.gh-actions.on_remote_red", "fail"),
        ("work.validation_trust.gh-actions.on_remote_red_keys", {"stateful": "fail"}),
        ("work.validation_trust.gh-actions", {"on_remote_red": "local"}),
    ],
)
def test_a_reader_below_the_remote_red_floor_is_refused(monkeypatch, dotted, value):
    """Without the generic segment the longest match was ``work.validation_trust`` (0.49.0),
    so a reader on 0.49.0-0.54.5 passed the guard and then rejected the document (RR.7)."""
    monkeypatch.delenv(MODE, raising=False)
    monkeypatch.setattr(guard, "switches", lambda: [])
    monkeypatch.setattr(guard, "fleet_readers", lambda: [("frame f1", "0.54.5")])
    monkeypatch.setattr(guard, "local_readers", lambda: [])
    refusal, _warnings = guard.preflight(dotted, value)
    assert refusal is not None and "needs readers on 0.54.6 or newer" in refusal
    assert "frame f1 on 0.54.5" in refusal
    monkeypatch.setattr(guard, "fleet_readers", lambda: [("frame f1", "0.54.6")])
    assert guard.preflight(dotted, value) == (None, [])


@pytest.mark.parametrize("value", [True, False])
def test_a_trust_entrys_share_key_needs_readers_that_know_it(monkeypatch, value):
    """bh-fy971z: ``share`` is new after 0.54.23, so either value of it is floored."""
    key = "work.validation_trust.gh-actions.share"
    _value_env(monkeypatch, lambda: [("frame f1", "0.54.23"), ("frame f2", "0.54.24")])
    refusal, _ = guard.preflight(key, value)
    assert refusal is not None and "work.validation_trust.*.share" in refusal
    assert "0.54.24 or newer" in refusal and "frame f1 on 0.54.23" in refusal
    assert "frame f2" not in refusal
    whole, _ = guard.preflight("work.validation_trust", {"gh-actions": {"share": value}})
    assert whole == refusal


@pytest.mark.parametrize("field", ["accept_at", "shadow_at"])
def test_finish_in_a_trust_entrys_columns_needs_readers_that_know_it(monkeypatch, field):
    """bh-op1a3u: a new member of a list value of an existing key is floored like a new value."""
    key = f"work.validation_trust.gh-actions.{field}"
    _value_env(monkeypatch, lambda: [("frame f1", "0.54.23"), ("frame f2", "0.54.24")])
    there = {"exists": lambda _k: True, "current": lambda _k: ["submit"]}
    refusal, _ = guard.preflight(key, ["submit", "finish"], **there)
    assert refusal is not None and "0.54.24 or newer" in refusal and "frame f1" in refusal
    assert guard.preflight(key, ["submit", "merge"], **there) == (None, [])
    assert guard.preflight(key, ["submit", "finish-exact"], **there) == (None, [])
    # A new list without ``finish`` keeps the section's own floor.
    _value_env(monkeypatch, lambda: [("frame f0", "0.48.0")])
    new, _ = guard.preflight(key, ["submit"])
    assert new is not None and "0.49.0 or newer" in new


def test_merge_wait_seconds_needs_readers_that_know_it(monkeypatch):
    _value_env(monkeypatch, lambda: [("frame f1", "0.54.23")])
    refusal, _ = guard.preflight("work.validation_trust.gh-actions.merge_wait_seconds", 900)
    assert refusal is not None and "0.54.24 or newer" in refusal


def test_predispatch_needs_readers_that_know_it(monkeypatch):
    _value_env(monkeypatch, lambda: [("frame f1", "0.54.23")])
    refusal, _ = guard.preflight("work.validation_trust.gh-actions.predispatch", True)
    assert refusal is not None and "0.54.24 or newer" in refusal
