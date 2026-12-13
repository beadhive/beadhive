"""ruamel's side of the native config-edit differential (bh-ijbztw, tests/native_config_edit.rs).

Usage: ``python config_edit_oracle.py [REAL_DIR]``. Prints one JSON list of cases, each
``{"id", "document", "edit", "text", "ruamel"}``: a document, an edit, and what the payload's
ruamel round trip writes for it (``null`` when ruamel itself refuses). The Rust test applies
its own editor to ``text`` and compares.

The edit set is the bh-n0tooh spike's, unchanged: it imports ``yaml_roundtrip`` from
``docs/spikes/scripts/bh-n0tooh`` (its fixtures, its edit tables, and its ``ruamel_apply``,
which re-implements ``config_edit._set_in`` / ``_unset_in`` on the payload's own
``round_trip_yaml()`` settings) and adds edits shaped like the oracle corpus's host config.
``REAL_DIR`` (optional) is a directory holding private copies of ``config.yaml``, ``fleet.yaml``
and ``hive.yaml``: the spike's real-document set, which is never committed, so it only runs
where an operator points the test at them (``BH_ROUNDTRIP_REAL_DIR``).

A test helper, not part of the shim: nothing under crates/*/src runs Python.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
SPIKE = ROOT / "docs" / "spikes" / "scripts" / "bh-n0tooh"


def load_spike():
    spec = importlib.util.spec_from_file_location("yaml_roundtrip", SPIKE / "yaml_roundtrip.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules["yaml_roundtrip"] = module
    spec.loader.exec_module(module)
    return module


# A host config shaped like the oracle corpus's `config-host` template (comments, a flow list,
# a single-quoted scalar, a comment after a value, nesting two deep).
CORPUS = (
    "# Fixture host config for the M3 oracle corpus. Every value here is planted.\n"
    "schema_version: 1\n"
    "providers: [github]\n"
    "work:\n"
    "  max_commits: 4\n"
    "  review_gate: human   # planted\n"
    "  validate_cmd: 'true'\n"
    "passthrough:\n"
    "  bd_enabled: true\n"
)

# A host config with the layouts that tempt a lossless editor: blank lines, comment blocks
# between entries and at the end, a quoted key value, a block list, an inline comment.
BUSY = (
    "schema_version: 1\n"
    "\n"
    "# the providers\n"
    "providers:\n"
    "  - github\n"
    "  - gitlab   # second\n"
    "\n"
    "# work settings\n"
    "work:\n"
    "  # how many\n"
    "  max_commits: 4\n"
    "\n"
    "  review_gate: human\n"
    '  integration_branch: "main"\n'
    "  beads:\n"
    "    route: api\n"
    "# trailing note\n"
)

#: Documents ruamel keeps byte for byte on a no-op, and ones it does not: the native editor must
#: call the first kind canonical and may not call a second kind canonical.
PROBES = {
    "plain": CORPUS,
    "busy": BUSY,
    "four-space-indent": "work:\n    max_commits: 4\n",
    "unindented-list": "providers:\n- github\n- gitlab\n",
    "list-offset-four": "providers:\n    - github\n",
    "double-space": "work:\n  max_commits:  4\n",
    "trailing-space": "work:\n  max_commits: 4 \n",
    "spaced-flow-list": "providers: [ github, gitlab ]\n",
    "tight-flow-list": "providers: [github,gitlab]\n",
    "flow-map": "work: {max_commits: 4}\n",
    "doc-start": "---\nwork:\n  max_commits: 4\n",
    "comment-before-dedent": "work:\n  a: 1\n  # note\nother: 2\n",
    "comment-at-column-zero": "work:\n  a: 1\n# note\n  b: 2\n",
    "comment-spacing": "work:\n  a: 1  # one space less\n  b: 2        # far\n",
    "double-quoted": 'work:\n  a: "x y"\n',
    "single-quoted": "work:\n  a: 'x y'\n",
    "blank-lines": "a: 1\n\n\nb: 2\n",
    "list-of-maps": (
        "schema_version: 1\nmanaged_repos:\n  - provider: github\n    org: o\n    repo: r\n"
        "    prefix: fx\n    work:\n      max_commits: 3\n  - provider: github\n    org: o\n"
        "    repo: s\n    prefix: fy\n"
    ),
    "no-final-newline": "a: 1",
    "key-with-dash": "a-b:\n  c_d: 1\n",
    "empty-flow-list": "providers: []\n",
}


def edits_for(spike) -> list[tuple[str, str, str, dict]]:
    """(id, document label, text, edit)."""
    rows: list[tuple[str, str, str, dict]] = []

    def add(document: str, text: str, name: str, edit: dict) -> None:
        rows.append((f"{document}:{name}", document, text, edit))

    # The spike's own edit tables, on its committed synthetic documents.
    host = spike.fixture("host-config")
    for name, edit in spike.HOST_EDITS.items():
        add("spike:host-config", host, name, edit)
    fleet = spike.fixture("fleet")
    for name, edit in spike.SYNTH_FLEET.items():
        add("spike:fleet", fleet, name, edit)
    anchors = spike.fixture("anchors")
    for name, edit in spike.ANCHOR_EDITS.items():
        add("spike:anchors", anchors, name, edit)
    crlf = host.replace("\n", "\r\n")
    for name, edit in spike.CRLF_EDITS.items():
        add("spike:host-config-crlf", crlf, name, edit)

    def s(path, value):
        return {"op": "set", "path": path.split("."), "value": value}

    def d(path):
        return {"op": "delete", "path": path.split(".")}

    for label, text in (("corpus", CORPUS), ("busy", BUSY)):
        add(label, text, "noop", {"op": "noop", "path": []})
        for name, edit in {
            "set-int": s("work.max_commits", 9),
            "set-int-wider": s("work.max_commits", 1000),
            "set-int-same": s("work.max_commits", 4),
            "set-string-same-width": s("work.review_gate", "agent"),
            "set-string-wider": s("work.review_gate", "gh:run"),
            "set-string-narrower": s("work.review_gate", "gh"),
            "set-string-words": s("work.validate_cmd", "just check --fast"),
            "set-string-colon": s("work.validate_cmd", "a:b"),
            "set-string-words-new": s("work.demo_cmd", "just check --fast"),
            "set-string-colon-new": s("work.demo_cmd", "gh:pr"),
            "set-string-over-quoted": s("work.validate_cmd", "plain"),
            "set-bool": s("passthrough.bd_enabled", False),
            "set-bool-new": s("passthrough.git_enabled", True),
            "set-new-leaf": s("work.integration_branch", "main"),
            "set-new-section": s("zz.yy", 1),
            "set-new-section-deep": s("zz.yy.xx", "v"),
            "set-new-nested-in-existing": s("work.beads.route", "cli"),
            "set-list-over-flow": s("providers", ["github", "gitlab"]),
            "set-list-one": s("providers", ["github"]),
            "set-list-over-block": s("providers", ["a", "b", "c"]),
            "set-list-new-top": s("extras", ["a", "b"]),
            "set-list-new-nested": s("work.tags", ["a", "b"]),
            "set-list-new-deep": s("work.beads.tags", ["a", "b"]),
            "set-over-section": s("work", 1),
            "set-through-scalar": s("work.max_commits.x", 1),
            "set-quoted-needed": s("work.validate_cmd", "ops: reader"),
            "set-reserved-word": s("work.validate_cmd", "yes"),
            "set-numeric-string": s("work.validate_cmd", "12"),
            "unset-leaf": d("work.validate_cmd"),
            "unset-commented-leaf": d("work.review_gate"),
            "unset-first-leaf": d("work.max_commits"),
            "unset-section": d("work"),
            "unset-pruning": d("passthrough.bd_enabled"),
            "unset-deep-pruning": d("work.beads.route"),
            "unset-list": d("providers"),
            "unset-first-key": d("schema_version"),
            "unset-missing": d("work.nope"),
            "unset-missing-parent": d("nope.key"),
        }.items():
            add(label, text, name, edit)

    for label, text in PROBES.items():
        add(f"probe:{label}", f"probe:{label}", "noop", {"op": "noop", "path": []})
        rows[-1] = (rows[-1][0], rows[-1][1], text, rows[-1][3])
    return rows


def real_documents(spike, directory: Path):
    real = directory
    yield "real:host-config", spike.exact(real / "config.yaml"), spike.HOST_EDITS
    yield "real:fleet", spike.exact(real / "fleet.yaml"), spike.REAL_FLEET
    yield "real:hive", spike.exact(real / "hive.yaml"), spike.HIVE_EDITS


def main(argv: list[str]) -> int:
    spike = load_spike()
    rows = edits_for(spike)
    if len(argv) > 1:
        for label, text, edits in real_documents(spike, Path(argv[1])):
            for name, edit in edits.items():
                rows.append((f"{label}:{name}", label, text, edit))
    cases = []
    for case_id, document, text, edit in rows:
        try:
            out = spike.ruamel_apply(text, edit)
        except Exception:  # noqa: BLE001 - a refusal by ruamel itself is data
            out = None
        cases.append(
            {"id": case_id, "document": document, "edit": edit, "text": text, "ruamel": out}
        )
    print(json.dumps(cases))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
