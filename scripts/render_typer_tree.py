#!/usr/bin/env python3
"""Dump the live Typer command tree for the Rust tree diff (bh-tprdxv).

`crates/beadhive/tests/tree_diff.rs` holds the command tree the crate generates from the operation
catalog to the Typer tree ``bh`` really parses (Rust ADR Decision 4, amendment A8 answer 3). Cargo
cannot import Typer, so this writes the Typer side as JSON: every group and command path, its
effective hidden state, and every parameter with its kind (argument or option) and spellings, as
Click sees them. Nothing else (no help text), so the dump changes only when the CLI's shape does.

Two lists name the Typer paths the catalog does not describe, so the diff can print them as known
differences instead of skipping them: the plugin manifest commands and groups (``app``'s manifest
metadata) and the transport-mechanic callbacks (``TRANSPORT_MECHANICS``, including the root).

The tree is composed as on a host with no config (the plugin mounts read the host config while
the tree is imported): ``main`` points ``HOME``, ``BH_HOME`` and ``BH_CONFIG`` at an empty scratch
directory first, as ``scripts/hermetic.sh`` does for the test lanes, so the dump does not depend on
the machine that wrote it.

``--check`` fails when the checked-in dump is not the live tree, ignoring the optional plugin
paths on both sides; without it the dump is rewritten.
The dump is a test input, never read by ``bh`` at runtime.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DUMP = Path("crates/beadhive/tests/fixtures/typer-tree.json")
FORMAT = 1
# The Pants backend plugin is optional and no longer in the default dependency groups (bh-e3z4fs),
# so whether its commands mount depends on the environment (`uv sync --all-packages` installs it,
# a plain `uv sync` does not). The committed dump keeps whatever rows it has; `--check` drops these
# paths from both the dump and the live tree before comparing, so it passes with or without them.
OPTIONAL_PLUGIN_PREFIXES = ("plugin pants",)


def _optional(path: str) -> bool:
    return any(path == p or path.startswith(p + " ") for p in OPTIONAL_PLUGIN_PREFIXES)


def without_optional(value: dict[str, Any]) -> dict[str, Any]:
    """``value`` with the optional plugins' rows removed, for comparing across environments."""

    out = dict(value)
    for key in ("groups", "commands"):
        out[key] = [r for r in value[key] if not _optional(r["path"])]
    out["plugin_manifest"] = {
        key: [p for p in paths if not _optional(p)]
        for key, paths in value["plugin_manifest"].items()
    }
    return out


def _parameter(param: Any) -> dict[str, Any]:
    option = param.param_type_name == "option"
    return {
        "name": param.name,
        "kind": "option" if option else "argument",
        "opts": list(param.opts) if option else [],
        "secondary_opts": list(param.secondary_opts) if option else [],
        "hidden": bool(getattr(param, "hidden", False)),
    }


def _walk(
    command: Any,
    path: tuple[str, ...],
    inherited_hidden: bool,
    groups: list[dict[str, Any]],
    commands: list[dict[str, Any]],
) -> None:
    for name, child in sorted(getattr(command, "commands", {}).items()):
        child_path = (*path, name)
        hidden = inherited_hidden or bool(child.hidden)
        row: dict[str, Any] = {
            "path": " ".join(child_path),
            "hidden": hidden,
            "parameters": [_parameter(p) for p in child.params],
        }
        if getattr(child, "commands", None) is not None:
            groups.append(row)
            _walk(child, child_path, hidden, groups, commands)
        else:
            settings = child.context_settings or {}
            row["allow_extra_args"] = bool(settings.get("allow_extra_args", False))
            row["ignore_unknown_options"] = bool(settings.get("ignore_unknown_options", False))
            commands.append(row)


def tree() -> dict[str, Any]:
    """The live Typer tree as the dump's JSON value."""

    from typer.main import get_command

    from beadhive.adapters.cli.declarations import TRANSPORT_MECHANICS
    from beadhive.cli import app

    root = get_command(app)
    groups: list[dict[str, Any]] = []
    commands: list[dict[str, Any]] = []
    _walk(root, (), False, groups, commands)
    return {
        "format": FORMAT,
        "generated_by": "scripts/render_typer_tree.py; regenerate it, never edit by hand",
        "root": {"parameters": [_parameter(p) for p in root.params]},
        "groups": sorted(groups, key=lambda row: row["path"]),
        "commands": sorted(commands, key=lambda row: row["path"]),
        "plugin_manifest": {
            "commands": sorted(app._bh_manifest_commands),
            "groups": sorted(app._bh_manifest_parents),
        },
        "transport_mechanics": sorted(mechanic.path for mechanic in TRANSPORT_MECHANICS),
    }


def render(value: dict[str, Any] | None = None) -> str:
    """The dump's text: one group or command per line, so a review diff shows what moved."""

    value = tree() if value is None else value
    lines = ["{"]
    keys = list(value)
    for index, key in enumerate(keys):
        comma = "," if index < len(keys) - 1 else ""
        item = value[key]
        if key in ("groups", "commands"):
            rows = [f"    {json.dumps(row, sort_keys=True)}" for row in item]
            body = ",\n".join(rows)
            lines.append(f"  {json.dumps(key)}: [\n{body}\n  ]{comma}")
        else:
            lines.append(f"  {json.dumps(key)}: {json.dumps(item, sort_keys=True)}{comma}")
    lines.append("}")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="fail when the dump is stale")
    args = parser.parse_args(argv)
    target = ROOT / DUMP
    if "beadhive" in sys.modules:
        parser.error("run this as a script: the command tree must be imported after the isolation")
    with tempfile.TemporaryDirectory(prefix="typer-tree-") as scratch:
        os.environ["HOME"] = scratch
        os.environ["BH_HOME"] = str(Path(scratch) / "home")
        os.environ["BH_CONFIG"] = str(Path(scratch) / "home" / "config.yaml")
        live = tree()
    if args.check:
        try:
            committed = json.loads(target.read_text(encoding="utf-8"))
            current = without_optional(committed) == without_optional(live)
        except (OSError, ValueError, KeyError, TypeError):
            current = False
        if not current:
            print(
                f"{DUMP} is not the live Typer tree; regenerate it with "
                "`uv run python scripts/render_typer_tree.py`",
                file=sys.stderr,
            )
            return 1
        return 0
    target.write_text(render(live), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
