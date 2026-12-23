"""Spike bh-si8qhh prototype: map repo paths to the ADRs that cite them. Not product code.

    uv run python docs/spikes/artifacts/bh-si8qhh/path_adr_map.py
        [--rev REV] [--extra-adr FILE ...] [--json]

Reads every ``docs/design/*adr*.md`` at REV (default the spike's base, ``37ae810a7``; plus
``--extra-adr`` files from disk, for policy ADRs that are not on main yet), collects each
backticked token or markdown link target that names a tracked path at REV (``:line`` and
``::test`` suffixes stripped), and prints, per area, the ADRs that cite a path in it.

Two counts of "cited by name" are printed. The strict one needs the full repo-relative path. The
lenient one also accepts a bare file name (``selective_validation.py:320``) or a dotted module
name (``selective_validation.run``) when exactly one code file has that name; it can over-count
(a dotted config key such as ``work.gate`` can resolve to a module called ``work.py``). Citation
is evidence that an ADR governs a path, not proof that every governing ADR is found: an ADR that
names a module only in prose is missed.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
from collections import Counter, defaultdict
from pathlib import Path

REPO = Path(__file__).resolve().parents[4]
TOKEN = re.compile(r"`([^`\s]+)`|\]\(([^)\s#]+)")
ROOTS = ("src/", "tests/", "scripts/", "packages/", "crates/", "docs/", ".github/")
SINGLE = ("justfile", "pyproject.toml", "uv.lock", "Cargo.toml", "lefthook.yml")


BASE_REV = "37ae810a7"
DOTTED = re.compile(r"^[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+$")
LENIENT_EXT = (".py", ".rs", ".toml", ".yml", ".yaml", ".sh", ".json")


def git(*args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=REPO, check=True, capture_output=True, text=True
    ).stdout


def tracked(rev: str) -> set[str]:
    return set(git("ls-tree", "-r", "--name-only", rev).splitlines())


CODE = ("src/", "tests/", "scripts/", "packages/", "crates/", ".github/", *SINGLE)


def area(path: str) -> str:
    """The unit a registry would scope by: a module package, a package, or a single file."""
    parts = path.split("/")
    if path.startswith("src/beadhive/modules/") and len(parts) > 4:
        return "/".join(parts[:4]) + "/"
    if path.startswith(("packages/", "crates/")) and len(parts) > 2:
        return "/".join(parts[:2]) + "/"
    if path.startswith(("tests/", ".github/", "src/beadhive/")) and len(parts) > 3:
        return "/".join(parts[:3]) + "/"
    return path


def normalise(token: str, adr: Path, files: set[str], dirs: set[str]) -> str | None:
    token = token.split("::")[0].rstrip(".,;:)")
    token = re.sub(r":\d+(-\d+)?$", "", token)
    if token.startswith(("../", "./")):
        token = str((REPO / adr.parent.relative_to(REPO) / token).resolve().relative_to(REPO))
    if token in files or token.rstrip("/") in dirs:
        return token.rstrip("/")
    if token.startswith(ROOTS) or token in SINGLE:
        return token if token in files else None
    return None


def lenient(token: str, by_suffix: dict[str, list[str]]) -> tuple[str, str] | None:
    """A bare file name or a dotted module name that names exactly one code file.

    Returns ``(kind, path)`` with kind ``file`` or ``dotted``.
    """
    token = token.split("::")[0].rstrip(".,;:)")
    token = re.sub(r"\(\)$", "", re.sub(r":\d+(-\d+)?$", "", token))
    if "/" in token:
        return None
    if token.endswith(LENIENT_EXT):
        hits = by_suffix.get(token, [])
        return ("file", hits[0]) if len(hits) == 1 else None
    if DOTTED.match(token):
        parts = token.split(".")
        for k in range(len(parts), 0, -1):  # longest module prefix first
            hits = by_suffix.get("/".join(parts[:k]) + ".py", [])
            if len(hits) == 1:
                return ("dotted", hits[0])
            if hits:
                return None
    return None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--rev", default=BASE_REV)
    parser.add_argument("--extra-adr", action="append", type=Path, default=[])
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    files = tracked(args.rev)
    dirs = {"/".join(f.split("/")[:i]) for f in files for i in range(1, f.count("/") + 1)}
    code_files = [f for f in files if f.startswith(CODE) and not f.startswith("tests/oracle/")]
    by_suffix: dict[str, list[str]] = defaultdict(list)
    for f in code_files:
        parts = f.split("/")
        for i in range(len(parts)):
            by_suffix["/".join(parts[i:])].append(f)
    adr_names = sorted(f for f in files if re.fullmatch(r"docs/design/[^/]*adr[^/]*\.md", f))
    texts = [(name, REPO / name, git("show", f"{args.rev}:{name}")) for name in adr_names]
    texts += [(str(extra), extra, extra.read_text()) for extra in args.extra_adr]
    cites: dict[str, set[str]] = defaultdict(set)
    loose: dict[str, set[str]] = defaultdict(set)
    loose_kind: dict[str, set[str]] = defaultdict(set)
    per_adr: Counter[str] = Counter()
    names = [name for name, _, _ in texts]
    anchor = REPO / adr_names[0]
    for name, adr, text in texts:
        label = Path(name).name
        for a, b in TOKEN.findall(text):
            path = normalise(a or b, adr if adr.is_relative_to(REPO) else anchor, files, dirs)
            if path and not path.startswith("docs/design/"):
                cites[path].add(label)
                per_adr[label] += 1
            elif path is None and a:
                hit = lenient(a, by_suffix)
                if hit:
                    loose[hit[1]].add(label)
                    loose_kind[hit[0]].add(hit[1])
    by_area: dict[str, Counter[str]] = defaultdict(Counter)
    for path, labels in cites.items():
        for label in labels:
            by_area[area(path)][label] += 1
    if args.json:
        print(json.dumps({k: sorted(v) for k, v in sorted(cites.items())}, indent=1))
        return 0
    stray = sorted({Path(n).name for n in names} - set(per_adr))
    code = {p: v for p, v in cites.items() if p.startswith(CODE)}
    print(f"ADRs read: {len(names)}; citing at least one tracked path: {len(per_adr)}")
    print(f"tracked paths cited: {len(cites)} of {len(files)} ({len(code)} of them code)")
    print(f"ADRs citing no tracked path: {stray}")
    exact = [f for f in code_files if f in cites]
    by_file_name = [f for f in code_files if f in cites or f in loose_kind["file"]]
    by_name = [f for f in code_files if f in cites or f in loose]
    # A bare `src/beadhive` or `tests` citation governs nothing in particular: count a directory
    # citation only when it is at least three segments deep (a module package, a test subtree).
    deep = [
        f
        for f in code_files
        if f in cites
        or any("/".join(f.split("/")[:i]) in cites for i in range(3, f.count("/") + 1))
    ]

    def pct(n: int) -> str:
        return f"{n} ({100 * n / len(code_files):.1f} %)"

    print(
        f"code files at {args.rev} (src, tests, scripts, packages, crates, .github; oracle corpus "
        f"excluded): {len(code_files)}\n"
        f"  cited by full path: {pct(len(exact))}\n"
        f"  cited by full path or a unique bare file name: {pct(len(by_file_name))}\n"
        f"  ... or also a dotted module name (over-counts config keys): {pct(len(by_name))}\n"
        f"  cited by full path or by a directory 3+ segments deep: {pct(len(deep))}"
    )
    for probe in ("src/beadhive/selective_validation.py",):
        print(
            f"  e.g. {probe}: by full path {sorted(cites.get(probe, ()))}; "
            f"leniently {sorted(loose.get(probe, ()))}"
        )
    code_areas = {k: v for k, v in by_area.items() if k.startswith(CODE)}
    print(f"code areas cited: {len(code_areas)}")
    print("\ncode area | ADRs citing a path in it (citations), most cited first, ties by name")
    for key in sorted(code_areas, key=lambda k: (-sum(code_areas[k].values()), k)):
        ranked = sorted(code_areas[key].items(), key=lambda kv: (-kv[1], kv[0]))[:5]
        top = ", ".join(f"{n} ({c})" for n, c in ranked)  # ties by name, so the output is stable
        print(f"{key} | {top}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
