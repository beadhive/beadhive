"""Regeneration and compatibility checks for the catalog-derived Typer groups."""

from __future__ import annotations

import hashlib
import inspect
import json
import re
from copy import deepcopy
from dataclasses import replace
from functools import wraps

import pytest
import typer
from typer.main import get_command
from typer.testing import CliRunner

from beadhive import cli, plan, work
from beadhive.adapters.cli.declarations import (
    PROJECTION_EXCLUSIONS,
    TRANSPORT_MECHANICS,
    command_declarations,
    parent_declarations,
)
from beadhive.adapters.cli.tree import project_cli_tree
from beadhive.cli_projection import (
    HAND_AUTHORED_CLI_GROUPS,
    MIGRATED_CLI_GROUPS,
    CatalogProjectionError,
    catalog_cli_groups,
    project_cli_group,
    validate_catalog_generation_rules,
    validate_migration_inventory,
)
from beadhive.operation_catalog import operations


def _click_inventory(app: typer.Typer) -> list[dict[str, object]]:
    rows = []
    for verb, command in get_command(app).commands.items():
        rows.append(
            {
                "verb": verb,
                "hidden": bool(command.hidden),
                "context": command.context_settings or {},
                "parameters": [
                    {
                        "name": parameter.name,
                        "opts": [
                            *getattr(parameter, "opts", ()),
                            *getattr(parameter, "secondary_opts", ()),
                        ],
                        "required": parameter.required,
                        "type": type(parameter).__name__,
                    }
                    for parameter in command.params
                ],
            }
        )
    return rows


def _digest(value: object) -> str:
    payload = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(payload).hexdigest()


# typer's renderer, not the projection, owns the help's box layout and option-type column: up to
# 0.27 it prints TEXT / INTEGER and nothing for a flag, from 0.28 <str> / <int> / <bool>, which
# also re-wraps the description column (bh-q2a2k). The help digest drops both so it pins the help
# CONTENT (panels, commands, options, descriptions, order) on every typer the range allows.
_TYPER_TYPE_TOKEN = re.compile(r"(?<!\S)(?:<[a-z_]+>|TEXT|INTEGER|FLOAT|BOOLEAN)(?!\S)")
_BOX_DRAWING = re.compile(r"[\u2500-\u257f]")


def _help_digest(text: str) -> str:
    text = _TYPER_TYPE_TOKEN.sub(" ", _BOX_DRAWING.sub(" ", text))
    return hashlib.sha256(" ".join(text.split()).encode()).hexdigest()


def _handlers(group: str) -> dict[str, object]:
    module = work if group == "work" else plan
    return dict(module.CLI_HANDLERS)


def test_migration_inventory_names_every_catalog_group() -> None:
    validate_migration_inventory()
    assert set(MIGRATED_CLI_GROUPS) == set(catalog_cli_groups())
    assert HAND_AUTHORED_CLI_GROUPS == ()
    assert set(MIGRATED_CLI_GROUPS).isdisjoint(HAND_AUTHORED_CLI_GROUPS)
    assert set(MIGRATED_CLI_GROUPS) | set(HAND_AUTHORED_CLI_GROUPS) == set(catalog_cli_groups())


def test_assembled_tree_is_entirely_catalog_derived_and_idempotent() -> None:
    declarations = command_declarations()
    parents = parent_declarations()
    # + work thread show / ingest / considered (bh-o9rep), then needs-info and wake (bh-61xkc),
    # then work delivery blocked / deprioritised (bh-dev42), then work investigate (bh-u3a53),
    # then the `labels` (4) and `triage` (4) groups (bh-v3fe7, wire 2.22.0), then
    # `work outbox backfill-close` (bh-pr5ll, wire 2.23.0), then `work outbox send-approved`
    # (bh-pc9rf, wire 2.24.0), then `work outbox reopen` (bh-ih484, wire 2.25.0), then
    # `work validation reindex` (bh-0qazu, wire 2.26.0), then `work delivery sweep` (bh-qwv0t),
    # then `backfill decide` and `backfill view decisions` (bh-2sicb, wire 2.30.0), then
    # `host release-check` (bh-vw6x2, wire 2.37.0), then `hq publish-registration`
    # (bh-8nla1l, wire 2.38.0), then the six `host runtime` verbs (bh-vukgy5), then
    # `work close`, `hq why` and `hive frames` (bh-sfp9o, wire 2.42.0), then
    # `host runtime launcher-restore` (bh-luz16s) and `host runtime adopt` and `unadopt`
    # (bh-2x5kma, wire 2.43.0), then `work refresh` (bh-d7bncq, wire 2.44.0), then
    # `hive flush` (bh-kptl2v, wire 2.45.0), then `host quiesce on`, `off` and `status`
    # (bh-d1d87j, wire 2.47.0)
    assert len(declarations) == 328
    assert {
        "hq.beadyard",
        "hq.beadyard-adopt",
        "hq.beadyard-policy-refresh",
    } <= {row.operation for row in declarations}
    assert (
        next(row for row in declarations if row.operation == "host.eligible").path
        == "host eligible"
    )
    # + work thread (bh-o9rep), work labels and work triage (bh-v3fe7), work validation (bh-0qazu),
    # backfill view (bh-cyqgr), host runtime (bh-vukgy5), host quiesce (bh-d1d87j)
    assert len(parents) == 49
    assert cli.CLI_PROJECTION.paths == tuple(row.path for row in declarations)
    assert cli.CLI_PROJECTION.operations == tuple(row.operation for row in declarations)
    assert cli.CLI_PROJECTION.parents == tuple(row.path for row in parents)
    assert cli.CLI_PROJECTION.transport_mechanics == (
        "<root>",
        "hive sync",
        "host",
        "host daemon",
    )
    assert tuple(row.path for row in TRANSPORT_MECHANICS) == (
        "<root>",
        "hive sync",
        "host",
        "host daemon",
    )
    assert PROJECTION_EXCLUSIONS == {}
    assert cli.CLI_PROJECTION.exclusions == ()
    assert cli.CLI_PROJECTION.unavailable_optional_plugins == ()

    before = _click_inventory(cli.app)
    before_infos = tuple(cli.app.registered_commands)
    before_callbacks = tuple(info.callback for info in before_infos)
    repeated = project_cli_tree(cli.app)
    assert repeated == cli.CLI_PROJECTION
    assert _click_inventory(cli.app) == before
    assert tuple(cli.app.registered_commands) != before_infos
    assert tuple(info.callback for info in cli.app.registered_commands) == before_callbacks


def test_work_and_plan_are_complete_deterministic_regenerations() -> None:
    expected = {"work": work, "plan": plan}
    for group, module in expected.items():
        scratch = typer.Typer(no_args_is_help=True)
        report = project_cli_group(scratch, group, _handlers(group))
        assert _click_inventory(scratch) == _click_inventory(module.app)
        assert report.operations == module.CLI_PROJECTION.operations
        assert report.paths == module.CLI_PROJECTION.paths
        assert report.digest == module.CLI_PROJECTION.digest


def test_generator_refuses_an_incomplete_handler_map() -> None:
    handlers = _handlers("plan")
    handlers.pop("plan.repair")
    with pytest.raises(CatalogProjectionError, match=r"missing=\['plan\.repair'\]"):
        project_cli_group(typer.Typer(), "plan", handlers)


def test_generated_projection_preserves_help_and_every_migrated_flag() -> None:
    # These hashes pin the full Click parameter inventory: names, long/short flags, arguments,
    # requiredness, hidden state, passthrough context, command ordering, and parameter types.
    # the intake verbs (bh-73td2) only ADD: dropping `import`, `discover`, `link`, the `delivery`
    # and `outbox` groups and accept's `--work` / `--new-work` leaves the pre-2.16.0 digest
    # 523f92a84e7bb9b61787123ef9918065a04d4b32e81bf3b1ff67be078f47dcb9. The `thread` group
    # (bh-o9rep) only ADDS too: dropping it leaves the pre-2.21.0 digest
    # 1ec6138a3f83c91abe367be7f62148ec783f2cd809016a07fa009f8ee5543c5d. `needs-info` and `wake`
    # (bh-61xkc) only ADD: dropping them leaves the bh-o9rep digest
    # 155573cc23c82872f9a40e11ce552758576708d92b0fe492d63fe271a534afe4. `investigate` (bh-u3a53)
    # only ADDS: dropping it leaves the bh-61xkc/bh-dev42 digest
    # 8d97e54bd45f5d0294eca2265dafdc560fce7f7979fbe865595d793d6d7918c3. The `labels` and `triage`
    # groups (bh-v3fe7) only ADD: dropping them leaves the bh-u3a53 digest
    # bfaeb8ba9168088715af40d27a1eb485baad3dcdde692755adf127b6dd9de026. The `validation` group
    # (bh-0qazu) only ADDS: dropping it leaves the bh-ih484 digest
    # ce6b8883e9e93a4e0faa89c3fd9145eeb410950f6ded1519d20ce1ea6009a5fe. `work close` (hive.sync,
    # bh-midl0; merged with main in bh-sfp9o.6) only ADDS: dropping it leaves main's digest
    # 2fa3806b9bbd73f1ddbaef63a4b3169b794dd6f8636f574f0b5eecefd65ba547. `work refresh`
    # (bh-d7bncq) only ADDS: dropping it leaves the previous digest
    # a53ff3ae143a30b6400d82338b25ca0aa2741d1278c5ef9ec7c9915585dd8d90. `work claim --refresh`
    # (bh-axpe3j) only ADDS: dropping it leaves the previous digest
    # 457b0bd6bc29b65222361bfcb322f308a3d53480f03cad47c0426888fc3033af. `work abandon --discard`
    # (bh-9yrn.4) only ADDS: dropping it leaves the bh-axpe3j digest
    # b179e05c66fb65ec23c4c858af94d53bfc591c9afd1a1c63460e09d45b866b50.
    assert _digest(_click_inventory(work.app)) == (
        "923a801c96e044f54130de1fe022ef969f0befe8be66a98cf0b59196e007cc52"
    )
    assert _digest(_click_inventory(plan.app)) == (
        "7156c6aeee559e071428f3e3856586da7500742420cbec3286bbf95db4493f19"
    )

    runner = CliRunner()
    invocation_env = {"COLUMNS": "120", "BH_SKIP_SETUP_CHECK": "1", "NO_COLOR": "1"}
    expected_help = {
        # The `backfill` group (bh-xxmb1) joins the Hive panel beside `backfill-complexity`.
        # The `escalate` summary no longer offers `hq init` (bh-2zogmu; previous digest
        # a521a356f2e7e6b93c80510a15dfb553b882d80081c339d361d0a4a822c17048).
        (): "af879295099167ecfa2556a9096d078f6499b89166a71747fdc1249c95ca50fb",
        # `work backup` (state/work pairing, bh-cqvj6) joins the command list; the intake verbs
        # and the `delivery` / `outbox` groups (bh-73td2) join after it, then `thread` (bh-o9rep),
        # then `needs-info` and `wake` (bh-61xkc), then `investigate` (bh-u3a53), then the
        # `labels` and `triage` groups (bh-v3fe7), then the `validation` group (bh-0qazu), then
        # `close` (hive.sync, bh-midl0; merged with main in bh-sfp9o.6), then `refresh`
        # (bh-d7bncq). The `show` help line now names the advisory lane (bh-lzr6j6.3; previous
        # digest b565f7a223d873717db14dac2143f327377cc91be0abdaac2fb397e09b5bc886). The `refresh`
        # help now names the regenerate tier's conflict reason and stale warning (bh-eceyr0;
        # previous digest cea3ae0cf450ad8d7449aa7aa57ec804011c4feb5800cc056059b1d6133da273).
        ("work",): "cd6b8de0630a249839b4de22915bcc7d9fdd26c62822a65e8e6a627bb8f8d927",
        ("plan",): "fbc6d3a66870dbee5175f04e6228acaf4a2c3f80c1e4164649207e5edaf3a0c7",
    }
    for path, digest in expected_help.items():
        result = runner.invoke(cli.app, [*path, "--help"], env=invocation_env)
        assert result.exit_code == 0
        assert _help_digest(result.stdout) == digest, path


def _registered(app: typer.Typer, prefix: tuple[str, ...]):
    for command in app.registered_commands:
        verb = command.name or command.callback.__name__.rstrip("_")
        yield (*prefix, verb), command
    for sub in app.registered_groups:
        yield from _registered(sub.typer_instance, (*prefix, str(sub.name)))


def test_naming_adr_is_a_generator_gate_and_generated_traces_are_exact() -> None:
    validate_catalog_generation_rules()
    for group, module in (("work", work), ("plan", plan)):
        registered = list(_registered(module.app, (group,)))
        # nested groups (``work delivery release``) register after the group's own leaves, so the
        # whole tree is compared by operation identity and each leaf's trace marker is exact
        assert sorted(".".join(path) for path, _ in registered) == sorted(
            module.CLI_PROJECTION.operations
        )
        assert tuple(" ".join(path) for path, _ in registered) != ()
        for path, command in registered:
            assert getattr(command.callback, "__otel_verb__", None) == ".".join(path)


def test_three_token_paths_mount_on_nested_groups_without_changing_two_token_leaves() -> None:
    assert "work delivery release" in work.CLI_PROJECTION.paths
    # the progress notices (bh-dev42) join the same nested group, additively
    assert {"work delivery blocked", "work delivery deprioritised"} <= set(
        work.CLI_PROJECTION.paths
    )
    assert {path for path in work.CLI_PROJECTION.paths if path.startswith("work outbox ")} == {
        f"work outbox {verb}"
        for verb in (
            "approve",
            "backfill-close",
            "discard",
            "draft",
            "reconcile",
            "reopen",
            "retry",
            "send",
            "send-approved",
            "show",
        )
    }
    nested = get_command(work.app)
    assert {"delivery", "outbox"} <= set(nested.commands)
    assert set(nested.commands["delivery"].commands) == {
        "blocked",
        "deprioritised",
        "release",
        "sweep",
    }
    # a two-token leaf stays directly under its group; a scratch regeneration agrees
    scratch = typer.Typer(no_args_is_help=True)
    report = project_cli_group(scratch, "work", _handlers("work"))
    assert report.digest == work.CLI_PROJECTION.digest
    assert set(get_command(scratch).commands) == set(nested.commands)


def test_abandon_help_explains_operator_identity_and_safe_cleanup() -> None:
    result = CliRunner().invoke(
        cli.app,
        ["work", "abandon", "--help"],
        env={"COLUMNS": "120", "BH_SKIP_SETUP_CHECK": "1", "NO_COLOR": "1"},
    )
    assert result.exit_code == 0
    text = " ".join(result.stdout.split())
    assert "BH_DEV=ops/<name>" in text
    assert "configured grace and replica" in text
    assert "--rm on a held claim refuses unchanged" in text


@pytest.mark.parametrize(
    ("operation_name", "surface", "field", "value", "rule"),
    [
        ("work.brief", "cli", "path", "work briefs", 1),
        ("work.list", "cli", "path", "work inventory", 2),
        ("work.show", "cli", "parameters", ["bead", "view", "json", "hive"], 3),
        ("plan.file", "mcp", "tool", "bd_create", 6),
        ("plan.status", "mcp", "resource", "beadhive://plan/", 7),
        ("work.brief", "cli", "path", "work ws-brief", 8),
    ],
)
def test_generator_rejects_catalog_breakage_for_naming_rules(
    operation_name: str,
    surface: str,
    field: str,
    value: object,
    rule: int,
) -> None:
    specs = list(operations())
    index = next(i for i, operation in enumerate(specs) if operation.name == operation_name)
    surfaces = deepcopy(specs[index].surfaces)
    surfaces[surface][field] = value
    specs[index] = replace(specs[index], surfaces=surfaces)
    with pytest.raises(CatalogProjectionError, match=rf"naming convention {rule}"):
        project_cli_group(
            typer.Typer(),
            operation_name.split(".", 1)[0],
            _handlers(operation_name.split(".", 1)[0]),
            operation_specs=specs,
        )


@pytest.mark.parametrize(
    "passthrough",
    [
        pytest.param(None, id="null"),
        pytest.param(False, id="false"),
        pytest.param("opaque-argv", id="wrong-type-string"),
        pytest.param([], id="wrong-type-list"),
        pytest.param({}, id="empty"),
        pytest.param({"mode": "opaque-argv"}, id="incomplete"),
        pytest.param(
            {
                "mode": "typed-options",
                "allow_extra_args": True,
                "ignore_unknown_options": True,
            },
            id="unsupported-mode",
        ),
        pytest.param(
            {
                "mode": "opaque-argv",
                "allow_extra_args": False,
                "ignore_unknown_options": True,
            },
            id="disabled-extra-args",
        ),
        pytest.param(
            {
                "mode": "opaque-argv",
                "allow_extra_args": True,
                "ignore_unknown_options": "true",
            },
            id="non-boolean-ignore-unknown",
        ),
        pytest.param(
            {
                "mode": "opaque-argv",
                "allow_extra_args": 1,
                "ignore_unknown_options": True,
            },
            id="integer-extra-args",
        ),
    ],
)
def test_generator_rejects_invalid_list_passthrough_modes(passthrough: object) -> None:
    specs = list(operations())
    index = next(i for i, operation in enumerate(specs) if operation.name == "work.list")
    surfaces = deepcopy(specs[index].surfaces)
    surfaces["cli"]["passthrough"] = passthrough
    specs[index] = replace(specs[index], surfaces=surfaces)

    with pytest.raises(CatalogProjectionError, match="naming convention 2"):
        project_cli_group(typer.Typer(), "work", _handlers("work"), operation_specs=specs)


def test_generator_rejects_non_boolean_as_json_through_projection() -> None:
    specs = list(operations())
    index = next(i for i, operation in enumerate(specs) if operation.name == "work.show")
    parameters = tuple(
        replace(parameter, schema={"type": "string"}) if parameter.name == "as_json" else parameter
        for parameter in specs[index].parameters
    )
    specs[index] = replace(specs[index], parameters=parameters)
    with pytest.raises(CatalogProjectionError, match="naming convention 3"):
        project_cli_group(typer.Typer(), "work", _handlers("work"), operation_specs=specs)


def test_generator_rejects_undeclared_format_through_projection() -> None:
    def bad_brief(
        bead: str = typer.Argument(...),
        hive: str = typer.Option("", "--hive"),
        format_: str = typer.Option("", "--format"),
    ) -> None:
        pass

    handlers = _handlers("work")
    handlers["work.brief"] = bad_brief
    with pytest.raises(CatalogProjectionError, match="naming convention 3"):
        project_cli_group(typer.Typer(), "work", handlers)


def test_generator_rejects_short_hive_flags() -> None:
    def bad_brief(
        bead: str = typer.Argument(...),
        hive: str = typer.Option("", "--hive", "-r"),
    ) -> None:
        pass

    handlers = _handlers("work")
    handlers["work.brief"] = bad_brief
    with pytest.raises(CatalogProjectionError, match="naming convention 4"):
        project_cli_group(typer.Typer(), "work", handlers)


def test_generator_rejects_missing_hive_scope() -> None:
    def bad_brief(bead: str = typer.Argument(...)) -> None:
        pass

    handlers = _handlers("work")
    handlers["work.brief"] = bad_brief
    with pytest.raises(CatalogProjectionError, match="naming convention 4"):
        project_cli_group(typer.Typer(), "work", handlers)


def test_generator_refuses_a_dropped_trace_wrapper(monkeypatch) -> None:
    monkeypatch.setattr("beadhive.cli_projection.otel.trace_verb", lambda _name: lambda fn: fn)
    with pytest.raises(CatalogProjectionError, match="naming convention 5"):
        project_cli_group(typer.Typer(), "plan", _handlers("plan"))


def test_generator_rejects_handler_docstring_residue_through_projection() -> None:
    handler = work.CLI_HANDLERS["work.brief"]

    @wraps(handler)
    def legacy_handler(*args, **kwargs):
        return handler(*args, **kwargs)

    legacy_handler.__doc__ = "Legacy ws handler exposed on the generated surface."
    handlers = _handlers("work")
    handlers["work.brief"] = legacy_handler
    with pytest.raises(CatalogProjectionError, match="naming convention 8"):
        project_cli_group(typer.Typer(), "work", handlers)


def test_canonical_json_and_hive_bindings_are_generated() -> None:
    for group in (work.app, plan.app):
        for command in get_command(group).commands.values():
            for parameter in command.params:
                opts = [
                    *getattr(parameter, "opts", ()),
                    *getattr(parameter, "secondary_opts", ()),
                ]
                if "--json" in opts:
                    assert parameter.name == "as_json"
                    assert opts == ["--json"]
                if "--hive" in opts:
                    assert parameter.name == "hive"
                    assert opts == ["--hive"]


def test_compatibility_parameter_adapters_leave_core_handlers_callable() -> None:
    # Catalog generation canonicalizes CLI parameter names without changing the historical
    # Python behavior-source signatures used by internal callers.
    assert "issue_type" in str(inspect.signature(work.CLI_HANDLERS["work.accept"].handler))
    assert "json_out" in str(inspect.signature(work.CLI_HANDLERS["work.show"].handler))
    generated = get_command(work.app).commands
    assert "type_" in {parameter.name for parameter in generated["accept"].params}
    assert "as_json" in {parameter.name for parameter in generated["show"].params}
