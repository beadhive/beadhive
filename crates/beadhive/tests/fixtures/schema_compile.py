"""Python's side of the schema-compile differential (`tests/schema_compile.rs`, bh-j2yucg).

Brought in from the bh-n0tooh spike (`docs/spikes/scripts/bh-n0tooh/schema_compile.py`, E5),
turned around: the Rust test drives, and this script reports Python's verdicts. It finds
every ``*.json`` under ``docs/schemas``, ``src/beadhive/schemas`` and ``packages`` that is an
object declaring ``$schema`` (skipping any ``tests`` or ``.venv`` directory), and checks each
with its dialect's ``jsonschema`` validator, ``check_schema``. It prints ONE JSON document:

    {"jsonschema": "<version>", "schemas": [{"path", "dialect", "ok", "error"}, ...]}

with paths relative to the repository root, sorted. The Rust test discovers the same files
itself, so a discovery drift on either side fails it. Run from the repository root:

    uv run --frozen python crates/beadhive/tests/fixtures/schema_compile.py
"""

from __future__ import annotations

import json
import pathlib
import sys
from importlib.metadata import version

import jsonschema

ROOTS = ("docs/schemas", "src/beadhive/schemas", "packages")
SKIPPED_DIRS = {"tests", ".venv"}


def schemas(repo: pathlib.Path) -> list[tuple[str, dict]]:
    found = []
    for root in ROOTS:
        for path in (repo / root).rglob("*.json"):
            rel = path.relative_to(repo)
            if SKIPPED_DIRS.intersection(rel.parts[:-1]):
                continue
            try:
                doc = json.loads(path.read_text(encoding="utf-8"))
            except (ValueError, UnicodeDecodeError):
                continue
            if isinstance(doc, dict) and "$schema" in doc:
                found.append((rel.as_posix(), doc))
    return sorted(found, key=lambda item: item[0])


def check(doc: dict) -> str | None:
    try:
        jsonschema.validators.validator_for(doc).check_schema(doc)
    except jsonschema.SchemaError as exc:
        return str(exc).splitlines()[0]
    return None


def main() -> None:
    rows = []
    # Most files are byte-for-byte copies across wire releases, and `check_schema` reads
    # nothing but the document, so its verdict is memoized by content: the same answers in
    # a fraction of the time (every wire release adds copies, never new work).
    verdicts: dict[str, str | None] = {}
    for rel, doc in schemas(pathlib.Path.cwd()):
        key = json.dumps(doc, sort_keys=True)
        if key not in verdicts:
            verdicts[key] = check(doc)
        error = verdicts[key]
        rows.append({"path": rel, "dialect": doc["$schema"], "ok": error is None, "error": error})
    json.dump({"jsonschema": version("jsonschema"), "schemas": rows}, sys.stdout)


if __name__ == "__main__":
    main()
