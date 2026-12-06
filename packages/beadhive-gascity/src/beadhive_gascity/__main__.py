"""`python -m beadhive_gascity city-config`: print what a city needs to host bh seats.

It prints, and writes nothing: a `[providers.<template>]` block for `city.toml` and the
`agents/<template>/agent.toml` file, filled in for THIS interpreter (the one that has beadhive
and this package installed). Paste them into the city yourself, then restart the city.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from .settings import DEFAULTS
from .spool import default_dir


def _toml_string(value: str) -> str:
    return json.dumps(value)  # a TOML basic string is a JSON string for these values


def city_config(*, python: str, template: str, spool: str) -> str:
    names = sorted({Path(python).name, Path(os.path.realpath(python)).name})
    command = f"{python} -m beadhive_gascity.session --spool {spool}"
    return (
        f"# city.toml: the provider bh seats run under\n"
        f"[providers.{template}]\n"
        f"command = {_toml_string(command)}\n"
        f'prompt_mode = "none"\n'
        f"ready_delay_ms = 0\n"
        f"process_names = [{', '.join(_toml_string(n) for n in names)}]\n"
        f"\n"
        f"# agents/{template}/agent.toml\n"
        f'provider = "{template}"\n'
        f"max_active_sessions = 8\n"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m beadhive_gascity")
    sub = parser.add_subparsers(dest="command", required=True)
    cc = sub.add_parser("city-config", help="print the provider and agent template to add")
    cc.add_argument("--template", default=str(DEFAULTS["template"]))
    cc.add_argument("--spool", default=None, help="plugins.gascity.spool_dir, if you set one")
    cc.add_argument("--python", default=sys.executable)
    args = parser.parse_args(argv)
    sys.stdout.write(
        city_config(
            python=args.python, template=args.template, spool=args.spool or str(default_dir())
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
