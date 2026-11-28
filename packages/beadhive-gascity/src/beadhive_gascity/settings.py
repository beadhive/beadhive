"""The `plugins.gascity` settings and their check (a JSON Schema, read by `bh` itself).

Standard library only and free of side effects: `bh config set`, `bh config validate` and a fleet
config publication import this module to judge a `plugins.gascity` block. Settings never enable
the runtime; `work.runtime: gascity` does.
"""

from __future__ import annotations

__all__ = ["DEFAULTS", "SCHEMA", "PLUGIN_ID"]

PLUGIN_ID = "gascity"

_NAME = "^[A-Za-z0-9][A-Za-z0-9_.-]*$"
_ABSOLUTE = "^/"

#: Values used when a key is absent. The schema's own `default`s are documentation only: `bh`
#: does not apply them.
DEFAULTS: dict[str, object] = {
    "template": "bh-seat",
    "gc_binary": "gc",
    "hold_after_result": 600.0,
    "gc_timeout": 120.0,
    "start_timeout": 300.0,
    "baml_required": False,
    "pass_env": [],
}

SCHEMA: dict[str, object] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "title": "plugins.gascity",
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "city_path": {
            "type": "string",
            "pattern": _ABSOLUTE,
            "description": "absolute path of the Gas City city directory that hosts the seats",
        },
        "template": {
            "type": "string",
            "pattern": _NAME,
            "default": DEFAULTS["template"],
            "description": "the city's agent template whose provider runs the seat session",
        },
        "gc_binary": {
            "type": "string",
            "minLength": 1,
            "default": DEFAULTS["gc_binary"],
            "description": "the gc program, a name looked up on PATH or an absolute path",
        },
        "spool_dir": {
            "type": "string",
            "pattern": _ABSOLUTE,
            "description": "where session inputs are left for the session program; default "
            "$BH_HOME/gascity/spool. Must match the provider command's --spool",
        },
        "state_dir": {
            "type": "string",
            "pattern": _ABSOLUTE,
            "description": "the seat manager's state directory; default $BH_HOME/seat-manager",
        },
        "hold_after_result": {
            "type": "number",
            "minimum": 0,
            "default": DEFAULTS["hold_after_result"],
            "description": "seconds the manager keeps running after it recorded the result, so "
            "closing the gc session is an ordinary stop",
        },
        "soft_linger": {
            "type": "number",
            "minimum": 0,
            "description": "seconds the manager waits after a SIGINT-only stop; raise it with "
            "gc's shutdown_timeout",
        },
        "gc_timeout": {
            "type": "number",
            "exclusiveMinimum": 0,
            "default": DEFAULTS["gc_timeout"],
            "description": "seconds one gc command may take",
        },
        "start_timeout": {
            "type": "number",
            "minimum": 0,
            "default": DEFAULTS["start_timeout"],
            "description": "seconds a turn may wait for its seat manager to start before it "
            "fails with the reason (a broken provider command); 0 waits for ever",
        },
        "baml_required": {
            "type": "boolean",
            "default": DEFAULTS["baml_required"],
            "description": "give each seat the launch checks of bh work loop --baml-required",
        },
        "pass_env": {
            "type": "array",
            "items": {"type": "string", "pattern": "^[A-Za-z_][A-Za-z0-9_]*$"},
            "default": DEFAULTS["pass_env"],
            "description": "names of further environment variables the seat needs from the "
            "loop's environment (written to an owner-only spool file)",
        },
    },
}
