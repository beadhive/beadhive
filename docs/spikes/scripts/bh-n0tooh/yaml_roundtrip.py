"""Compare comment-preserving YAML editors on bh config edits (bh-n0tooh spike).

Applies the edits ``bh config set`` / ``unset`` / ``set --hive`` make (set a nested key,
create missing parents, append a list item, delete a key and prune empty parents) with:

* ``ruamel`` — today's behaviour: ``round_trip_yaml()`` from
  ``beadhive.modules.config.adapters.yaml_store`` (preserve_quotes, indent 2/4/2, width 4096)
  and the ``_set_in`` / ``_unset_in`` edit semantics, re-implemented here so the harness needs
  no bh install;
* each Rust engine of the ``yamlrt`` prototype (``yaml-edit``, ``nondestructive``,
  ``yamlpatch``).

For every (document, edit, engine) it records: whether the engine succeeded; whether the
result is **semantically** what ruamel produced (both re-read with a safe loader); whether it is
**byte-identical** to ruamel's output; how many lines differ from the input (a minimal edit
changes only the edited lines); and how many input comment lines were lost.

Synthetic fixtures (``fixtures/*.yaml.md``) are committed and their diffs are recorded. Real
documents (``--real DIR`` holding ``config.yaml`` / ``fleet.yaml`` copies) are measured, but
only counts are written: their contents never reach the results file.

    uv run --no-project --with ruamel.yaml==0.19.1 python yaml_roundtrip.py \
        --yamlrt /path/to/yamlrt --out results/yaml-roundtrip.json [--real DIR]
"""

from __future__ import annotations

import argparse
import collections
import difflib
import io
import json
import pathlib
import subprocess
import tempfile
from typing import Any

from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap

HERE = pathlib.Path(__file__).resolve().parent
ENGINES = ("yaml-edit", "nondestructive", "yamlpatch")

# Edits per document shape. Paths are schema keys only; values are synthetic.
HOST_EDITS = {
    "noop": {"op": "noop", "path": []},
    "set-existing-int": {
        "op": "set",
        "path": ["work", "validation_broker", "budget", "cpu"],
        "value": 12,
    },
    "set-beside-col0-comments": {"op": "set", "path": ["dolt", "backend"], "value": "server"},
    "set-new-leaf": {"op": "set", "path": ["worktrees", "reclaim_cap"], "value": 4},
    "set-new-nested": {"op": "set", "path": ["backfill", "judge", "enabled"], "value": True},
    "set-needs-quotes": {"op": "set", "path": ["work", "identity", "name"], "value": "ops: reader"},
    "append-needs-quotes": {
        "op": "append",
        "path": ["plugins", "tracker-github", "write", "labels", "owned_prefixes"],
        "value": "triage:",
    },
    "delete-prune": {"op": "delete", "path": ["intake", "external", "needs_info", "enabled"]},
}


def fleet_edits(block_with_comments: int, block_first: int, flow: int, attest: int) -> dict:
    return {
        "noop": {"op": "noop", "path": []},
        "hive-set-after-comments": {
            "op": "set",
            "path": ["managed_repos", block_with_comments, "work", "validate_cmd"],
            "value": "just check-fast",
        },
        "hive-set-new-nested": {
            "op": "set",
            "path": ["managed_repos", block_first, "work", "beads", "route"],
            "value": "api",
        },
        "hive-set-in-flow-entry": {
            "op": "set",
            "path": ["managed_repos", flow, "work", "validate_cmd"],
            "value": "just ci",
        },
        "set-beside-block-scalars": {
            "op": "set",
            "path": ["managed_repos", attest, "work", "attest", "semantic", "enabled"],
            "value": False,
        },
        "append-flow-seq": {
            "op": "append",
            "path": ["dimensions", "model", "values"],
            "value": "opus-next",
        },
        "delete-top-level-leaf": {"op": "delete", "path": ["exclude", "repos"]},
    }


ANCHOR_EDITS = {
    "noop": {"op": "noop", "path": []},
    "set-in-anchored-map": {"op": "set", "path": ["defaults", "max_commits"], "value": 7},
    "set-in-merging-map": {"op": "set", "path": ["hives", "alpha", "prefix"], "value": "ax"},
    "append-anchored-seq": {"op": "append", "path": ["shared_list"], "value": "dev:"},
    "delete-override": {"op": "delete", "path": ["hives", "beta", "max_commits"]},
}

# A per-hive HQ document (hives/<provider>/<org>/<repo>.yaml): flat, ruamel-written.
HIVE_EDITS = {
    "noop": {"op": "noop", "path": []},
    "set-existing": {"op": "set", "path": ["observed_by_bd_version"], "value": "9.9.9"},
    "set-new-leaf": {"op": "set", "path": ["notes"], "value": "synthetic"},
    "delete-leaf": {"op": "delete", "path": ["observed_by_host"]},
}

# CRLF line endings (Windows checkouts, G6): the same host-config edits on a CRLF copy.
CRLF_EDITS = {
    k: HOST_EDITS[k] for k in ("noop", "set-existing-int", "set-new-nested", "delete-prune")
}

# Index choices for the real fleet.yaml (entries with comment blocks, a flow entry, attest).
REAL_FLEET = fleet_edits(block_with_comments=4, block_first=0, flow=7, attest=5)
SYNTH_FLEET = fleet_edits(block_with_comments=1, block_first=0, flow=2, attest=1)


def round_trip_yaml() -> YAML:
    yaml = YAML()
    yaml.preserve_quotes = True
    yaml.indent(mapping=2, sequence=4, offset=2)
    yaml.width = 4096
    return yaml


def ruamel_apply(text: str, edit: dict) -> str:
    yaml = round_trip_yaml()
    cfg = yaml.load(text)
    path, op = edit["path"], edit["op"]
    if op == "set":
        node = cfg
        for part in path[:-1]:
            child = node[part] if isinstance(part, int) else node.get(part)
            if child is None:
                child = CommentedMap()
                node[part] = child
            node = child
        node[path[-1]] = edit["value"]
    elif op == "append":
        node = cfg
        for part in path:
            node = node[part]
        node.append(edit["value"])
    elif op == "delete":
        chain, node = [cfg], cfg
        for part in path[:-1]:
            node = node[part]
            chain.append(node)
        del node[path[-1]]
        for ancestor in range(len(path) - 1, 0, -1):
            if chain[ancestor]:
                break
            del chain[ancestor - 1][path[ancestor - 1]]
    stream = io.StringIO()
    yaml.dump(cfg, stream)
    return stream.getvalue()


def rust_apply(binary: str, engine: str, text: str, edit: dict) -> tuple[str | None, str]:
    with tempfile.TemporaryDirectory() as tmp:
        doc = pathlib.Path(tmp, "doc.yaml")
        spec = pathlib.Path(tmp, "edit.json")
        doc.write_bytes(text.encode())  # bytes: no newline translation (CRLF cases)
        spec.write_text(json.dumps(edit))
        proc = subprocess.run(
            [binary, engine, str(doc), str(spec)], capture_output=True, timeout=60
        )
    if proc.returncode != 0:
        return None, proc.stderr.decode(errors="replace").strip()[:300]
    return proc.stdout.decode(), ""


def safe(text: str) -> Any:
    return YAML(typ="safe", pure=True).load(text)


def changed_lines(before: str, after: str) -> int:
    return sum(
        1
        for line in difflib.unified_diff(before.splitlines(), after.splitlines(), lineterm="", n=0)
        if line[:1] in "+-" and not line.startswith(("+++", "---"))
    )


def comment_lines(text: str) -> collections.Counter:
    return collections.Counter(
        line.strip() for line in text.splitlines() if line.strip().startswith("#")
    )


def endings(text: str) -> dict:
    """Line-ending census: a CRLF input should come back all-CRLF, with nothing bare."""
    crlf = text.count("\r\n")
    return {"crlf_lines": crlf, "bare_lf_lines": text.count("\n") - crlf}


def lost_comments(before: str, after: str) -> int:
    return sum((comment_lines(before) - comment_lines(after)).values())


def evaluate(name: str, text: str, edits: dict, binary: str, keep_diffs: bool) -> list[dict]:
    rows = []
    for edit_name, edit in edits.items():
        try:
            oracle = ruamel_apply(text, edit)
            oracle_error = ""
        except Exception as exc:  # noqa: BLE001 - recorded, not raised
            oracle, oracle_error = None, f"{type(exc).__name__}: {exc}"[:300]
        base = {
            "document": name,
            "edit": edit_name,
            "op": edit["op"],
            "path": edit["path"],
        }
        rows.append(
            {
                **base,
                "engine": "ruamel",
                "ok": oracle is not None,
                "error": oracle_error,
                "lines_changed": changed_lines(text, oracle) if oracle is not None else None,
                "comments_lost": lost_comments(text, oracle) if oracle is not None else None,
                "identical_to_input": oracle == text,
                **(endings(oracle) if oracle is not None else {}),
                **({"diff": diff(text, oracle)} if keep_diffs and oracle is not None else {}),
            }
        )
        for engine in ENGINES:
            out, err = rust_apply(binary, engine, text, edit)
            row = {**base, "engine": engine, "ok": out is not None, "error": err}
            if out is not None:
                try:
                    semantic = oracle is not None and safe(out) == safe(oracle)
                    parse_error = ""
                except Exception as exc:  # noqa: BLE001
                    semantic, parse_error = False, f"output does not parse: {type(exc).__name__}"
                row.update(
                    {
                        "semantic_match_ruamel": semantic,
                        "parse_error": parse_error,
                        "bytes_match_ruamel": out == oracle,
                        "identical_to_input": out == text,
                        "lines_changed": changed_lines(text, out),
                        "comments_lost": lost_comments(text, out),
                        **endings(out),
                    }
                )
                if keep_diffs:
                    row["diff"] = diff(text, out)
            rows.append(row)
    return rows


def diff(before: str, after: str) -> str:
    return "\n".join(
        difflib.unified_diff(
            before.splitlines(), after.splitlines(), "input", "output", lineterm="", n=1
        )
    )


def exact(path: pathlib.Path) -> str:
    """The file's text with its line endings untouched (``read_text`` would translate them)."""
    return path.read_bytes().decode()


def fixture(name: str) -> str:
    text = (HERE / "fixtures" / f"{name}.yaml.md").read_text()
    body = text.split("\n```", 1)[1].split("\n", 1)[1]
    return body.rsplit("\n```", 1)[0] + "\n"


def summarize(rows: list[dict]) -> dict:
    summary: dict = {}
    for row in rows:
        key = f"{row['document']}|{row['engine']}"
        s = summary.setdefault(
            key,
            {
                "edits": 0,
                "ok": 0,
                "semantic": 0,
                "bytes_match_ruamel": 0,
                "comments_lost": 0,
                "lines_changed": 0,
            },
        )
        s["edits"] += 1
        s["ok"] += int(row["ok"])
        if row["engine"] == "ruamel":
            s["semantic"] += int(row["ok"])
            s["bytes_match_ruamel"] += int(row["ok"])
        else:
            s["semantic"] += int(bool(row.get("semantic_match_ruamel")))
            s["bytes_match_ruamel"] += int(bool(row.get("bytes_match_ruamel")))
        s["comments_lost"] += row.get("comments_lost") or 0
        s["lines_changed"] += row.get("lines_changed") or 0
    return summary


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--yamlrt", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument(
        "--real", help="directory with copies of config.yaml, fleet.yaml and one hive.yaml"
    )
    args = parser.parse_args()
    rows = []
    rows += evaluate("synthetic:host-config", fixture("host-config"), HOST_EDITS, args.yamlrt, True)
    rows += evaluate("synthetic:fleet", fixture("fleet"), SYNTH_FLEET, args.yamlrt, True)
    rows += evaluate("synthetic:anchors", fixture("anchors"), ANCHOR_EDITS, args.yamlrt, True)
    crlf = fixture("host-config").replace("\n", "\r\n")
    rows += evaluate("synthetic:host-config-crlf", crlf, CRLF_EDITS, args.yamlrt, False)
    if args.real:
        real = pathlib.Path(args.real)
        rows += evaluate(
            "real:host-config", exact(real / "config.yaml"), HOST_EDITS, args.yamlrt, False
        )
        rows += evaluate("real:fleet", exact(real / "fleet.yaml"), REAL_FLEET, args.yamlrt, False)
        hive = exact(real / "hive.yaml")
        rows += evaluate("real:hive", hive, HIVE_EDITS, args.yamlrt, False)
        for row in rows:  # error text from a real document may quote it; keep only the class
            if row["document"].startswith("real:") and row.get("error"):
                row["error"] = row["error"].split(":", 1)[0]
    pathlib.Path(args.out).write_text(
        json.dumps({"summary": summarize(rows), "rows": rows}, indent=1, sort_keys=True) + "\n"
    )
    for key, s in summarize(rows).items():
        print(key, s)


if __name__ == "__main__":
    main()
