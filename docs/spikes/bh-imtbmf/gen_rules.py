"""Transcribe each pinned source into flat rows (source, target, next_to, contains, kind)."""

import json
import re
import sys

S = sys.argv[1]
rows = []


def add(src, t, n=(), c=(), kind="dir"):
    r = (src, t, "+".join(n), "+".join(c), kind)
    if r not in rows:
        rows.append(r)


# npkill: parsed from profiles.constants.ts
ts = open(S + "/npkill/src/core/constants/profiles.constants.ts").read()
body = ts[ts.index("const GRADLE_BUILD_OUTPUTS") : ts.index("const ALL_TARGETS")]


def names(s):
    return re.findall(r"'([^']+)'", s or "")


for m in re.finditer(
    r"\{\s*target:\s*'([^']+)'(?:,\s*nextTo:\s*\[([^\]]*)\])?(?:,\s*contains:\s*\[([^\]]*)\])?,?\s*\}",
    body,
):
    add("npkill", m[1], names(m[2]), names(m[3]))
for block in re.findall(r"targets:\s*\[(.*?)\n\s*\],|targets:\s*\[([^\[\]{}]*)\]", body, re.S):
    text = re.sub(r"\{.*?\}", "", "".join(block), flags=re.S)
    for n in names(text):
        add("npkill", n)
# asimov: data/sentinels.tsv verbatim
for line in open(S + "/asimov/data/sentinels.tsv"):
    f = line.rstrip("\n").split("\t")
    if len(f) >= 2 and not line.startswith("#"):
        add("asimov", f[0], [f[1]])
# projclean: README rule table
for m in re.finditer(
    r"^\| \S+\s*\| `([^`@]+)(?:@([^`]+))?`", open(S + "/projclean/README.md").read(), re.M
):
    for t in m[1].split(","):
        for d in m[2].split(",") if m[2] else [None]:
            add("projclean", t, [d] if d else [])
# kondo: PROJECT_*_DIRS constants joined to their marker files
rs = open(S + "/kondo/kondo-lib/src/lib.rs").read()
dirs = {
    m[1]: re.findall(r'"([^"]+)"', m[2])
    for m in re.finditer(r"const PROJECT_(\w+)_DIRS: \[&str; \d+\] = \[(.*?)\];", rs, re.S)
}
markers = {
    "CARGO": ["Cargo.toml"],
    "NODE": ["package.json"],
    "UNITY": ["Assembly-CSharp.csproj"],
    "STACK": ["stack.yaml"],
    "CABAL": ["cabal.project"],
    "SBT": ["build.sbt"],
    "MVN": ["pom.xml"],
    "GRADLE": ["build.gradle", "build.gradle.kts"],
    "CMAKE": ["CMakeLists.txt"],
    "UNREAL": ["*.uproject"],
    "JUPYTER": ["*.ipynb"],
    "PYTHON": ["*.py"],
    "PIXI": ["pixi.toml"],
    "COMPOSER": ["composer.json"],
    "PUB": ["pubspec.yaml"],
    "ELIXIR": ["mix.exs"],
    "SWIFT": ["Package.swift"],
    "ZIG": ["build.zig"],
    "GODOT_4": ["project.godot"],
    "DOTNET": ["*.csproj", "*.fsproj"],
    "TURBOREPO": ["turbo.json"],
    "TERRAFORM": [".terraform.lock.hcl"],
    "COCOAPODS": ["Podfile"],
}
for k, ms in markers.items():
    for m in ms:
        for d in dirs[k]:
            add("kondo", d, [m])
add("cachedirtag", "*", c=["CACHEDIR.TAG(genuine)"])
# claudekit: cleanup.md patterns (hints)
md = open(S + "/claudekit/src/commands/dev/cleanup.md").read()
sec = md[md.index("## Target Files") : md.index("## Safety Rules")]
for p in re.findall(r"^- `([^`]+)`(?:, `([^`]+)`)?(?:, `([^`]+)`)?", sec, re.M):
    for g in p:
        if g and "*" in g:
            add("claudekit", g, kind="any")
for g in [
    "node_modules",
    ".venv",
    "__pycache__",
    "*.pyc",
    ".pytest_cache",
    ".ruff_cache",
    "dist",
    "build",
    ".mypy_cache",
    ".beads/backup",
]:
    add("bh-today", g, kind="any")
fields = ("source", "target", "next_to", "contains", "kind")
body = ",\n".join(json.dumps(dict(zip(fields, row, strict=True))) for row in rows)
print("[\n" + body + "\n]")
