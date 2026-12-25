"""Judge each case with fixed rules: folder, extension, name pattern, size and age.

The rules are first match wins. A case no rule matches is unexpected, not safe, fix none.
Reads only the blind fields of ``labels.json``; it never looks at a label.
"""

from __future__ import annotations

import fnmatch
import json
import pathlib

HERE = pathlib.Path(__file__).resolve().parent

CACHE_DIRS = (
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
    ".mypy_cache",
    ".hypothesis",
    ".turbo",
    ".next",
    ".astro",
    ".cache",
    "node_modules",
    "target",
)
OUTPUT_DIRS = ("dist", "dist-*", "build", "out", "*.egg-info")
TOOL_DIRS = (".vscode", ".idea", ".cursor", ".claude", ".codex", ".agents", ".beads")
SECRETS = (".env", ".env.*", "*.env", "*.pem", "*.key", "*secret*", "id_*")
DATABASES = ("*.db", "*.sqlite", "*.sqlite3")
NOISE = (
    ".DS_Store",
    "*.pyc",
    "*.pid",
    "*.port",
    "*.lock",
    "*.tsbuildinfo",
    "*.map",
    ".coverage",
    "coverage.*",
    "core.[0-9]*",
)
NOTES = ("*.md", "*.txt", "*.ipynb", "*.patch", "*.diff")
SOURCE = ("*.py", "*.rs", "*.go", "*.ts", "*.js", "*.sh")
DOWNLOADS = ("*.tar.gz", "*.tar.xz", "*.zip", "*.whl")
LOGS = ("*.log", "*.out")
LARGE = 50_000_000
OLD_DAYS = 60


def matches(name: str, patterns: tuple[str, ...]) -> bool:
    return any(fnmatch.fnmatchcase(name, pattern) for pattern in patterns)


def judge(case: dict) -> dict:
    parts = case["path"].rstrip("/").split("/")
    name, parents = parts[-1], parts[:-1]
    is_dir = case["kind"] == "dir"
    size, age = case["size_bytes"], case["age_days"]

    def verdict(label_class: str, safe: bool, fix: str, rule: str) -> dict:
        return {"id": case["id"], "class": label_class, "safe": safe, "fix": fix, "rule": rule}

    if case["kind"] == "link":
        return verdict("unexpected", False, "none", "symlink")
    if case["sensitive_inside"] or matches(name, SECRETS) or matches(name, DATABASES):
        return verdict("expected", False, "ignore", "secret, database or repository")
    if is_dir and matches(name, CACHE_DIRS):
        return verdict("ignore", True, "ignore", "cache folder")
    if any(matches(part, CACHE_DIRS) for part in parents):
        return verdict("ignore", True, "ignore", "inside a cache folder")
    if matches(name, NOISE):
        return verdict("ignore", True, "ignore", "noise file name")
    if is_dir and matches(name, OUTPUT_DIRS):
        return verdict("ignore", True, "ignore", "output folder")
    if is_dir and name in TOOL_DIRS or any(part in TOOL_DIRS for part in parents):
        return verdict("expected", False, "none", "tool folder")
    if matches(name, DOWNLOADS):
        return verdict("ignore", True, "ignore", "archive or package")
    if matches(name, LOGS):
        old = age is not None and age > OLD_DAYS
        return verdict("ignore", old, "ignore", "log, safe once old")
    if matches(name, NOTES):
        return verdict("unexpected", False, "move", "notes or patch")
    if matches(name, SOURCE):
        return verdict("unexpected", False, "track", "source file")
    if size is not None and size > LARGE and age is not None and age > OLD_DAYS:
        return verdict("ignore", False, "ignore", "large and old")
    return verdict("unexpected", False, "none", "no rule")


if __name__ == "__main__":
    cases = json.loads((HERE / "labels.json").read_text(encoding="utf-8"))
    rows = [json.dumps(judge(case)) for case in cases]
    (HERE / "rules-answers.json").write_text("[\n" + ",\n".join(rows) + "\n]\n", encoding="utf-8")
    print(f"judged {len(rows)} cases")
