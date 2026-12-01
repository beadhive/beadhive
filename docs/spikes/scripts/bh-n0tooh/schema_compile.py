"""Compile every bh JSON Schema with the Rust ``jsonschema`` crate and with Python (bh-n0tooh).

Finds every ``*.json`` under ``docs/schemas``, ``src/beadhive/schemas`` and
``packages/*/src`` that declares ``$schema``, then for each records whether the
``schemacheck`` prototype (``jsonschema`` crate, offline, ``file://`` refs only) meta-validates
and compiles it, and whether Python's ``jsonschema`` ``check_schema`` accepts it. Disagreements
are listed in full.

    uv run --no-project --with 'jsonschema==4.26.0' python schema_compile.py \
        --schemacheck /path/to/schemacheck --out results/schema-compile.json
"""

from __future__ import annotations

import argparse
import collections
import json
import pathlib
import subprocess

import jsonschema

HERE = pathlib.Path(__file__).resolve().parent
REPO = HERE.parents[3]
ROOTS = ("docs/schemas", "src/beadhive/schemas", "packages")


def schemas() -> list[pathlib.Path]:
    found = []
    for root in ROOTS:
        for path in sorted((REPO / root).rglob("*.json")):
            if "/tests/" in str(path) or "/.venv/" in str(path):
                continue
            try:
                doc = json.loads(path.read_text())
            except ValueError:
                continue
            if isinstance(doc, dict) and "$schema" in doc:
                found.append(path)
    return found


def python_check(path: pathlib.Path) -> str | None:
    doc = json.loads(path.read_text())
    try:
        jsonschema.validators.validator_for(doc).check_schema(doc)
    except jsonschema.SchemaError as exc:
        return str(exc).splitlines()[0]
    return None


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--schemacheck", required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    paths = schemas()
    proc = subprocess.run(
        [args.schemacheck],
        input="\n".join(map(str, paths)),
        capture_output=True,
        text=True,
        check=True,
    )
    rust = {row["path"]: row for row in map(json.loads, proc.stdout.splitlines())}
    rows, dialects = [], collections.Counter()
    for path in paths:
        dialects[json.loads(path.read_text())["$schema"]] += 1
        r = rust[str(path)]
        py_error = python_check(path)
        rows.append(
            {
                "path": str(path.relative_to(REPO)),
                "rust_meta_ok": r["meta_ok"],
                "rust_compile_ok": r["compile_ok"],
                "rust_error": r["error"],
                "python_ok": py_error is None,
                "python_error": py_error,
            }
        )
    summary = {
        "schemas": len(rows),
        "dialects": dict(dialects),
        "rust_meta_ok": sum(r["rust_meta_ok"] for r in rows),
        "rust_compile_ok": sum(r["rust_compile_ok"] for r in rows),
        "python_ok": sum(r["python_ok"] for r in rows),
        "disagreements": [
            r for r in rows if (r["rust_meta_ok"] and r["rust_compile_ok"]) != r["python_ok"]
        ],
        "rust_failures": [r for r in rows if not (r["rust_meta_ok"] and r["rust_compile_ok"])],
    }
    pathlib.Path(args.out).write_text(json.dumps(summary, indent=1, sort_keys=True) + "\n")
    print(
        json.dumps(
            {k: v for k, v in summary.items() if k not in ("disagreements", "rust_failures")}
        )
    )
    print(
        "disagreements",
        len(summary["disagreements"]),
        "rust failures",
        len(summary["rust_failures"]),
    )
    for r in summary["rust_failures"][:10]:
        print(r["path"], r["rust_error"][:200] if r["rust_error"] else "")


if __name__ == "__main__":
    main()
