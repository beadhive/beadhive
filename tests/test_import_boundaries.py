from __future__ import annotations

import sys
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from scripts import check_import_boundaries as boundaries  # noqa: E402


def _write_source(root: Path, relative: str, source: str = "") -> None:
    path = root / "src" / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source, encoding="utf-8")


def _write_ledger(root: Path, extra: str = "", *, members: tuple[str, ...] = ()) -> Path:
    path = root / "ledger.toml"
    edges = "".join(f"  {member},\n" for member in members)
    path.write_text(
        f"""\
format_version = 1

[cycle_snapshot]
edges = [
{edges}]

{extra}
""",
        encoding="utf-8",
    )
    return path


def _member(importer: str, imported: str, *symbols: str) -> str:
    """One ``[cycle_snapshot] edges`` record for a fixture module under ``src/beadhive``."""
    rendered = ", ".join(f'"{symbol}"' for symbol in symbols or (f"beadhive.{imported}",))
    return (
        f'{{ importer_path = "src/beadhive/{importer}.py", '
        f'imported_module = "beadhive.{imported}", symbols = [{rendered}] }}'
    )


def _feedback_edge(importer: str, imported: str, *symbols: str) -> str:
    """An active ``[[cycle_exception]]`` for a fixture module under ``src/beadhive``."""
    rendered = ", ".join(f'"{symbol}"' for symbol in symbols or (f"beadhive.{imported}",))
    return f"""
[[cycle_exception]]
id = "cycle-{importer}-{imported}"
status = "active"
importer = "beadhive.{importer}"
importer_path = "src/beadhive/{importer}.py"
imported_module = "beadhive.{imported}"
symbols = [{rendered}]
target_owner_package = "src/beadhive"
successor = "bh-inqwc"
reason = "test fixture feedback edge"
consumer_inventory.production = "fixture"
consumer_inventory.tests = "fixture"
consumer_inventory.docs = "fixture"
consumer_inventory.external = "none"
executable_test = "tests/test_import_boundaries.py"
test_closure = "focused"
introduced_commit = "fixture-introduction"
last_verified_commit = "fixture-verification"
expiry_trigger = "remove the exact fixture edge"
"""


def _write_root_manifest(
    root: Path,
    *,
    public_facades: tuple[str, ...] = (),
    composition_boundaries: tuple[str, ...] = (),
    legacy_implementations: tuple[str, ...] = (),
) -> Path:
    classes = [("package_metadata", ("src/beadhive/__init__.py",))]
    classes.extend(
        (role, paths)
        for role, paths in (
            ("public_facade", public_facades),
            ("composition_boundary", composition_boundaries),
            ("legacy_implementation", legacy_implementations),
        )
        if paths
    )
    rows = ["format_version = 1", ""]
    for role, paths in classes:
        rows.extend(
            [
                "[[root_class]]",
                f'role = "{role}"',
                'owner = "fixture owner"',
                'rationale = "fixture classification"',
                "paths = [",
                *(f'  "{path}",' for path in paths),
                "]",
                "",
            ]
        )
    path = root / "root-ownership.toml"
    path.write_text("\n".join(rows), encoding="utf-8")
    return path


def _boundary_exception(*, omit: str = "", **overrides: str) -> str:
    fields = {
        "id": "application-cli-app",
        "status": "active",
        "importer": "beadhive.modules.orders.application.handler",
        "importer_path": "src/beadhive/modules/orders/application/handler.py",
        "imported_module": "beadhive.cli",
        "symbol": "beadhive.cli.app",
        "target_owner_package": "modules/orders",
        "successor": "bh-inqwc",
        "reason": "test fixture exception",
        "executable_test": "tests/test_import_boundaries.py",
        "test_closure": "focused",
        "introduced_commit": "fixture-introduction",
        "last_verified_commit": "fixture-verification",
        "expiry_trigger": "remove the exact fixture import",
    }
    fields.update(overrides)
    lines = ["[[boundary_exception]]"]
    lines.extend(f'{key} = "{value}"' for key, value in fields.items() if key != omit)
    lines.append(
        'consumer_inventory = { production = "fixture", tests = "fixture", '
        'docs = "fixture", external = "none" }'
    )
    return "\n".join(lines)


def _facade(*, facade_path: str) -> str:
    return f"""
[[facade]]
id = "fixture-facade"
status = "active"
facade_path = "{facade_path}"
preserved_symbols = ["public_api"]
target_owner_package = "modules/orders"
successor = "bh-inqwc"
reason = "test fixture facade"
consumer_inventory.production = "fixture"
consumer_inventory.tests = "fixture"
consumer_inventory.docs = "fixture"
consumer_inventory.external = "none"
executable_test = "tests/test_import_boundaries.py"
test_closure = "focused"
introduced_commit = "fixture-introduction"
last_verified_commit = "fixture-verification"
expiry_trigger = "remove after the fixture consumer inventory reaches zero"
"""


def test_allowed_application_imports_its_domain_without_executing_source(tmp_path: Path) -> None:
    source_root = tmp_path / "src"
    _write_source(
        tmp_path,
        "beadhive/modules/orders/application/handler.py",
        "from beadhive.modules.orders.domain.model import Order\n"
        "raise RuntimeError('the checker imported production source')\n",
    )
    _write_source(
        tmp_path,
        "beadhive/modules/orders/domain/model.py",
        "class Order: ...\nraise RuntimeError('the checker imported domain source')\n",
    )

    result = boundaries.check(source_root, _write_ledger(tmp_path))

    assert result.errors == ()


def test_application_import_of_cli_fails_with_exact_path_and_symbol(tmp_path: Path) -> None:
    source_root = tmp_path / "src"
    _write_source(
        tmp_path,
        "beadhive/modules/orders/application/handler.py",
        "from beadhive.cli import app\n",
    )
    _write_source(tmp_path, "beadhive/cli.py", "app = object()\n")

    result = boundaries.check(source_root, _write_ledger(tmp_path))

    assert result.errors == (
        "src/beadhive/modules/orders/application/handler.py: forbidden application runtime "
        "import beadhive.modules.orders.application.handler -> beadhive.cli.app",
    )


@pytest.mark.parametrize(
    "source",
    [
        'import importlib\nimportlib.import_module("beadhive.cli")\n',
        'from importlib import import_module as load\nload("beadhive.cli")\n',
    ],
)
def test_literal_importlib_import_of_cli_fails(tmp_path: Path, source: str) -> None:
    source_root = tmp_path / "src"
    _write_source(tmp_path, "beadhive/modules/orders/application/handler.py", source)
    _write_source(tmp_path, "beadhive/cli.py")

    result = boundaries.check(source_root, _write_ledger(tmp_path))

    assert any(
        "forbidden application runtime import "
        "beadhive.modules.orders.application.handler -> beadhive.cli" in error
        for error in result.errors
    )


def test_literal_builtin_import_allows_inward_dependency(tmp_path: Path) -> None:
    source_root = tmp_path / "src"
    _write_source(
        tmp_path,
        "beadhive/modules/orders/application/handler.py",
        '__import__("beadhive.modules.orders.domain.model", fromlist=["Order"])\n',
    )
    _write_source(tmp_path, "beadhive/modules/orders/domain/model.py", "class Order: ...\n")

    result = boundaries.check(source_root, _write_ledger(tmp_path))

    assert result.errors == ()


@pytest.mark.parametrize(
    "source, function",
    [
        (
            "import importlib\ntarget = 'beadhive.cli'\nimportlib.import_module(target)\n",
            "importlib.import_module",
        ),
        ("target = 'beadhive.cli'\n__import__(target)\n", "__import__"),
    ],
)
def test_nonliteral_dynamic_import_fails_closed(tmp_path: Path, source: str, function: str) -> None:
    source_root = tmp_path / "src"
    _write_source(tmp_path, "beadhive/modules/orders/application/handler.py", source)

    result = boundaries.check(source_root, _write_ledger(tmp_path))

    assert (
        "src/beadhive/modules/orders/application/handler.py: nonliteral dynamic import cannot "
        f"be verified in application/orders: {function}"
    ) in result.errors


def test_exact_boundary_exception_permits_only_its_recorded_edge(tmp_path: Path) -> None:
    source_root = tmp_path / "src"
    _write_source(
        tmp_path,
        "beadhive/modules/orders/application/handler.py",
        "from beadhive.cli import app\n",
    )
    _write_source(tmp_path, "beadhive/cli.py", "app = object()\n")

    result = boundaries.check(source_root, _write_ledger(tmp_path, _boundary_exception()))

    assert result.errors == ()


@pytest.mark.parametrize("missing_field", ["importer_path", "imported_module"])
def test_boundary_exception_missing_exact_edge_field_cannot_bypass_rule(
    tmp_path: Path, missing_field: str
) -> None:
    source_root = tmp_path / "src"
    _write_source(
        tmp_path,
        "beadhive/modules/orders/application/handler.py",
        "from beadhive.cli import app\n",
    )
    _write_source(tmp_path, "beadhive/cli.py", "app = object()\n")

    result = boundaries.check(
        source_root,
        _write_ledger(tmp_path, _boundary_exception(omit=missing_field)),
    )

    assert any(f"missing {missing_field}" in error for error in result.errors)
    assert any("forbidden application runtime import" in error for error in result.errors)


@pytest.mark.parametrize(
    "field, wrong_value",
    [
        ("importer_path", "src/beadhive/modules/orders/application/other.py"),
        ("imported_module", "beadhive.mcp"),
    ],
)
def test_boundary_exception_must_match_exact_path_and_module(
    tmp_path: Path, field: str, wrong_value: str
) -> None:
    source_root = tmp_path / "src"
    _write_source(
        tmp_path,
        "beadhive/modules/orders/application/handler.py",
        "from beadhive.cli import app\n",
    )
    _write_source(tmp_path, "beadhive/cli.py", "app = object()\n")

    result = boundaries.check(
        source_root,
        _write_ledger(tmp_path, _boundary_exception(**{field: wrong_value})),
    )

    assert any("forbidden application runtime import" in error for error in result.errors)
    assert any("stale boundary exception" in error for error in result.errors)


@pytest.mark.parametrize(
    "field",
    ["target_owner_package", "successor", "expiry_trigger"],
)
def test_empty_ownership_or_expiry_metadata_is_rejected(tmp_path: Path, field: str) -> None:
    source_root = tmp_path / "src"
    _write_source(
        tmp_path,
        "beadhive/modules/orders/application/handler.py",
        "from beadhive.cli import app\n",
    )
    _write_source(tmp_path, "beadhive/cli.py", "app = object()\n")

    result = boundaries.check(
        source_root,
        _write_ledger(tmp_path, _boundary_exception(**{field: ""})),
    )

    assert any(f"{field} must be a non-empty string" in error for error in result.errors)


def test_registered_root_facade_is_allowed_without_importing_source(tmp_path: Path) -> None:
    source_root = tmp_path / "src"
    _write_source(tmp_path, "beadhive/__init__.py")
    _write_source(
        tmp_path,
        "beadhive/orders.py",
        "public_api = object()\nraise RuntimeError('the root guard imported production source')\n",
    )
    facade_path = "src/beadhive/orders.py"

    result = boundaries.check(
        source_root,
        _write_ledger(tmp_path, _facade(facade_path=facade_path)),
        _write_root_manifest(tmp_path, public_facades=(facade_path,)),
    )

    assert result.errors == ()


def test_documented_root_composition_boundary_is_allowed(tmp_path: Path) -> None:
    source_root = tmp_path / "src"
    _write_source(tmp_path, "beadhive/__init__.py")
    _write_source(
        tmp_path,
        "beadhive/process_root.py",
        "def main() -> int:\n    return 0\n",
    )

    result = boundaries.check(
        source_root,
        _write_ledger(tmp_path),
        _write_root_manifest(
            tmp_path,
            composition_boundaries=("src/beadhive/process_root.py",),
        ),
    )

    assert result.errors == ()


def test_unowned_root_implementation_is_rejected(tmp_path: Path) -> None:
    source_root = tmp_path / "src"
    _write_source(tmp_path, "beadhive/__init__.py")
    _write_source(tmp_path, "beadhive/unowned.py", "def behavior() -> None: ...\n")

    result = boundaries.check(
        source_root,
        _write_ledger(tmp_path),
        _write_root_manifest(tmp_path),
    )

    assert len(result.errors) == 1
    message = result.errors[0]
    assert message.startswith("unowned package-root implementation: src/beadhive/unowned.py;")
    assert "add 'src/beadhive/unowned.py' to a [[root_class]] paths list" in message
    assert "root-ownership.toml" in message


def test_root_facade_classification_requires_active_ledger_record(tmp_path: Path) -> None:
    source_root = tmp_path / "src"
    _write_source(tmp_path, "beadhive/__init__.py")
    _write_source(tmp_path, "beadhive/unregistered_facade.py", "public_api = object()\n")
    facade_path = "src/beadhive/unregistered_facade.py"

    result = boundaries.check(
        source_root,
        _write_ledger(tmp_path),
        _write_root_manifest(tmp_path, public_facades=(facade_path,)),
    )

    assert result.errors == (
        f"root public facade is not active in exception ledger: {facade_path}",
    )


def test_domain_import_of_opentelemetry_sdk_fails(tmp_path: Path) -> None:
    source_root = tmp_path / "src"
    _write_source(
        tmp_path,
        "beadhive/modules/orders/domain/model.py",
        "from opentelemetry.sdk.trace import TracerProvider\n",
    )

    result = boundaries.check(source_root, _write_ledger(tmp_path))

    assert result.errors == (
        "src/beadhive/modules/orders/domain/model.py: forbidden domain runtime import "
        "beadhive.modules.orders.domain.model -> opentelemetry.sdk.trace.TracerProvider",
    )


@pytest.mark.reads_repo(paths=["src/beadhive/**"])
def test_real_opentelemetry_imports_are_confined_to_adapter_and_composition_owners() -> None:
    _modules, edges, _dynamic = boundaries.collect_imports(_REPO_ROOT / "src")
    opentelemetry_edges = tuple(
        edge for edge in edges if edge.imported_module.startswith("opentelemetry")
    )
    sdk_edges = tuple(
        edge
        for edge in opentelemetry_edges
        if any(symbol.startswith("opentelemetry.sdk") for symbol in edge.symbols)
    )

    assert sdk_edges
    assert {edge.importer for edge in sdk_edges} == {"beadhive.otel"}
    assert {edge.importer for edge in opentelemetry_edges} <= {
        "beadhive.otel",
        "beadhive.log",
        "beadhive.daemon_telemetry",
    }
    assert not [
        edge
        for edge in opentelemetry_edges
        if edge.importer.startswith("beadhive.kernel.")
        or ".application." in edge.importer
        or ".domain." in edge.importer
    ]


@pytest.mark.reads_repo(paths=["src/beadhive/**"])
def test_worktree_routes_do_not_pull_bd_cli_into_the_legacy_cycle() -> None:
    modules, edges, _dynamic = boundaries.collect_imports(_REPO_ROOT / "src")
    components, _cyclic = boundaries._cyclic_edges(modules, edges)

    assert not [
        edge
        for edge in edges
        if edge.importer == "beadhive.worktree" and edge.imported_module == "beadhive.bd_cli"
    ]
    assert all("beadhive.bd_cli" not in component for component in components)


def test_cross_capability_domain_import_fails_direction_rule(tmp_path: Path) -> None:
    source_root = tmp_path / "src"
    _write_source(
        tmp_path,
        "beadhive/modules/orders/domain/model.py",
        "from beadhive.modules.billing.domain.invoice import Invoice\n",
    )
    _write_source(tmp_path, "beadhive/modules/billing/domain/invoice.py", "class Invoice: ...\n")

    result = boundaries.check(source_root, _write_ledger(tmp_path))

    assert any(
        "forbidden dependency direction domain/orders -> domain/billing" in error
        for error in result.errors
    )


def test_new_cycle_fails_without_an_exact_owned_exception(tmp_path: Path) -> None:
    source_root = tmp_path / "src"
    _write_source(tmp_path, "beadhive/first.py", "from beadhive import second\n")
    _write_source(tmp_path, "beadhive/second.py", "from beadhive import first\n")

    result = boundaries.check(source_root, _write_ledger(tmp_path))

    unrecorded = [error for error in result.errors if error.startswith("unrecorded import-cycle")]
    assert [error.split(";")[0] for error in unrecorded] == [
        "unrecorded import-cycle edge (new, or its symbols changed): "
        "beadhive.first -> beadhive.second",
        "unrecorded import-cycle edge (new, or its symbols changed): "
        "beadhive.second -> beadhive.first",
    ]
    assert "unowned import cycle: beadhive.first -> beadhive.second" in result.errors


def _owned_cycle(tmp_path: Path) -> None:
    """``first -> second`` (a cycle_snapshot line) closed by ``second -> first`` (an exception)."""
    _write_source(tmp_path, "beadhive/first.py", "from beadhive import second\n")
    _write_source(tmp_path, "beadhive/second.py", "from beadhive import first\n")


def _owned_ledger(tmp_path: Path, *members: str) -> Path:
    return _write_ledger(
        tmp_path,
        _feedback_edge("second", "first"),
        members=(_member("first", "second"), *members),
    )


def test_every_cyclic_edge_recorded_exactly_once_passes(tmp_path: Path) -> None:
    _owned_cycle(tmp_path)

    result = boundaries.check(tmp_path / "src", _owned_ledger(tmp_path))

    assert result.errors == ()
    assert (result.cyclic_components, result.cyclic_edges) == (1, 2)
    assert (result.cyclic_modules, result.cyclic_symbols) == (2, 2)


def test_new_edge_closing_a_cycle_through_an_owned_exception_fails_and_names_it(
    tmp_path: Path,
) -> None:
    """Acceptance row 3. The feedback-arc check alone passes this tree: with the exception edge
    removed the graph is acyclic. Only the per-edge records catch the two new cyclic edges."""
    _owned_cycle(tmp_path)
    _write_source(
        tmp_path, "beadhive/first.py", "from beadhive import second\nfrom beadhive import third\n"
    )
    _write_source(tmp_path, "beadhive/third.py", "from beadhive import second\n")

    result = boundaries.check(tmp_path / "src", _owned_ledger(tmp_path))

    assert not any(error.startswith("unowned import cycle") for error in result.errors)
    assert result.errors == (
        "unrecorded import-cycle edge (new, or its symbols changed): beadhive.first -> "
        "beadhive.third; remove the import, or add exactly "
        + _member("first", "third")
        + " to [cycle_snapshot] edges as a reviewed change",
        "unrecorded import-cycle edge (new, or its symbols changed): beadhive.third -> "
        "beadhive.second; remove the import, or add exactly "
        + _member("third", "second")
        + " to [cycle_snapshot] edges as a reviewed change",
    )

    recorded = _owned_ledger(tmp_path, _member("first", "third"), _member("third", "second"))
    assert boundaries.check(tmp_path / "src", recorded).errors == ()


def test_new_symbol_on_a_recorded_cyclic_edge_fails(tmp_path: Path) -> None:
    _owned_cycle(tmp_path)
    _write_source(tmp_path, "beadhive/first.py", "from beadhive.second import helper\n")

    errors = boundaries.check(tmp_path / "src", _owned_ledger(tmp_path)).errors

    assert any(
        error.startswith("unrecorded import-cycle edge") and "beadhive.second.helper" in error
        for error in errors
    )
    assert (
        "stale cycle_snapshot edge (no longer an import-cycle edge, or its symbols changed); "
        "delete it: " + _member("first", "second")
    ) in errors


def test_cycle_records_whose_edge_no_longer_exists_are_reported_stale(tmp_path: Path) -> None:
    """Acceptance row 4: the exception's edge is gone, so it and the line it kept cyclic are
    both stale."""
    _owned_cycle(tmp_path)
    _write_source(tmp_path, "beadhive/second.py", "")

    errors = boundaries.check(tmp_path / "src", _owned_ledger(tmp_path)).errors

    assert errors == (
        "stale cycle exception (edge or symbols changed): ('beadhive.second', "
        "'src/beadhive/second.py', 'beadhive.first', ('beadhive.first',))",
        "stale cycle_snapshot edge (no longer an import-cycle edge, or its symbols changed); "
        "delete it: " + _member("first", "second"),
    )


def test_missing_cycle_snapshot_table_fails_closed(tmp_path: Path) -> None:
    _write_source(tmp_path, "beadhive/first.py")
    ledger = tmp_path / "ledger.toml"
    ledger.write_text("format_version = 1\n", encoding="utf-8")

    errors = boundaries.check(tmp_path / "src", ledger).errors

    assert errors == ("ledger [cycle_snapshot] table is missing; it must hold an edges list",)


@pytest.mark.parametrize(
    ("table", "expected"),
    [
        pytest.param(
            '[cycle_snapshot]\nedges = []\nsha256 = "x"\nedges_count = 0\n',
            "ledger [cycle_snapshot] carries edges_count, sha256; the cycle aggregate is derived "
            "at check time from the per-edge records, so delete these keys",
            id="committed-aggregate",
        ),
        pytest.param(
            "[cycle_snapshot]\n",
            "ledger [cycle_snapshot] edges must be a list of exact edge records",
            id="no-edges",
        ),
        pytest.param(
            '[cycle_snapshot]\nedges = [{ importer_path = "src/beadhive/first.py" }]\n',
            "ledger [cycle_snapshot] edges[0]: must have exactly the keys importer_path, "
            "imported_module, symbols",
            id="missing-field",
        ),
        pytest.param(
            '[cycle_snapshot]\nedges = [{ importer_path = "src/beadhive/first.py", '
            'imported_module = "beadhive.second", symbols = [] }]\n',
            "ledger [cycle_snapshot] edges[0]: importer_path and imported_module must be "
            "non-empty strings and symbols a non-empty string list",
            id="empty-symbols",
        ),
        pytest.param(
            '[cycle_snapshot]\nedges = [{ importer_path = "src/beadhive/*.py", '
            'imported_module = "beadhive.second", symbols = ["beadhive.second"] }]\n',
            "ledger [cycle_snapshot] edges[0]: wildcards are forbidden",
            id="wildcard",
        ),
    ],
)
def test_malformed_cycle_snapshot_fails_closed(tmp_path: Path, table: str, expected: str) -> None:
    _write_source(tmp_path, "beadhive/first.py")
    ledger = tmp_path / "ledger.toml"
    ledger.write_text(f"format_version = 1\n\n{table}", encoding="utf-8")

    assert expected in boundaries.check(tmp_path / "src", ledger).errors


def test_duplicate_out_of_order_and_exception_shadowing_records_fail(tmp_path: Path) -> None:
    _owned_cycle(tmp_path)
    ledger = _write_ledger(
        tmp_path,
        _feedback_edge("second", "first"),
        members=(
            _member("second", "first"),
            _member("first", "second"),
            _member("first", "second"),
        ),
    )

    errors = boundaries.check(tmp_path / "src", ledger).errors

    assert "ledger [cycle_snapshot] edges[1]: out of order; keep edges sorted by " in "".join(
        errors
    )
    assert (
        "ledger [cycle_snapshot] edges[2]: duplicate edge " + _member("first", "second") in errors
    )
    assert (
        "cycle_snapshot edge duplicates an active cycle_exception; delete it: "
        + _member("second", "first")
    ) in errors


def test_rendered_cycle_snapshot_records_every_non_exception_cyclic_edge(tmp_path: Path) -> None:
    _owned_cycle(tmp_path)
    _write_source(
        tmp_path, "beadhive/first.py", "from beadhive import second\nfrom beadhive import third\n"
    )
    _write_source(tmp_path, "beadhive/third.py", "from beadhive import second\n")
    ledger = _write_ledger(tmp_path, _feedback_edge("second", "first"))

    rendered = boundaries.render_cycle_snapshot(tmp_path / "src", ledger)

    assert rendered == (
        "[cycle_snapshot]\nedges = [\n"
        f"  {_member('first', 'second')},\n"
        f"  {_member('first', 'third')},\n"
        f"  {_member('third', 'second')},\n"
        "]\n"
    )
    recorded = _owned_ledger(tmp_path, _member("first", "third"), _member("third", "second"))
    assert boundaries.check(tmp_path / "src", recorded).errors == ()


def test_wildcard_exception_is_rejected(tmp_path: Path) -> None:
    source_root = tmp_path / "src"
    _write_source(tmp_path, "beadhive/first.py")
    wildcard = """
[[cycle_exception]]
id = "bad-wildcard"
status = "active"
importer = "beadhive.*"
importer_path = "src/beadhive/*.py"
imported_module = "beadhive.other"
symbols = ["beadhive.other.*"]
target_owner_package = "src/beadhive"
successor = "bh-inqwc"
reason = "bad fixture"
consumer_inventory = { production = "fixture", tests = "fixture", docs = "fixture" }
executable_test = "tests/test_import_boundaries.py"
test_closure = "focused"
introduced_commit = "fixture"
last_verified_commit = "fixture"
expiry_trigger = "remove fixture edge"
"""

    result = boundaries.check(source_root, _write_ledger(tmp_path, wildcard))

    assert "ledger cycle_exception bad-wildcard: wildcards are forbidden" in result.errors
