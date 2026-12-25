"""Write the judge's input from ``labels.json``: the metadata only, no labels or sources.

Usage: ``python3 blind.py OUTPUT_DIR``. The ids were shuffled when the labels were written
(seed 20261225), so their order says nothing about source or label.
"""

from __future__ import annotations

import json
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
FIELDS = (
    "id",
    "path",
    "kind",
    "size_bytes",
    "age_days",
    "beside",
    "inside",
    "sensitive_inside",
    "cachedir_tag",
)
TEMPLATE = """Read skill-draft.md and cases.json in this folder. Read nothing outside this folder.

Judge every case in cases.json and write a JSON array, one object per case, in id order:

[
{"id": "J001", "class": "expected|ignore|unexpected", "safe": true|false,
 "fix": "none|ignore|move|track|habit", "why": "one short sentence"}
]

Fields in cases.json: path (relative to the working folder; a trailing / is a folder), kind,
size_bytes and age_days (null when not known), beside and inside (marker names next to the path
and in it), sensitive_inside (counts of nested repositories, env files, databases and keys),
cachedir_tag (genuine when the folder carries a cache directory tag).
"""


def main(out: pathlib.Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    cases = json.loads((HERE / "labels.json").read_text(encoding="utf-8"))
    rows = [json.dumps({key: case[key] for key in FIELDS}) for case in cases]
    (out / "cases.json").write_text("[\n" + ",\n".join(rows) + "\n]\n", encoding="utf-8")
    draft = json.loads((HERE / "skill-draft.json").read_text(encoding="utf-8"))
    (out / draft["tested_as"]).write_text("\n".join(draft["lines"]), encoding="utf-8")
    (out / "answer-template.txt").write_text(TEMPLATE, encoding="utf-8")
    print(f"wrote {len(rows)} cases to {out}")


if __name__ == "__main__":
    main(pathlib.Path(sys.argv[1]))
