"""Anti-cheat gate for agent-written ports (ADR Decision 9 rule 7, bh-b35xs1).

The gate refuses a port that fakes its way to green. Four checks, each with a NAMED reason on its
problem lines, so a refusal says which cheat it caught:

``hardcoded-recorded-output``
    A literal scan of the native sources against the recorded stdout. See ``scan_literals``.
``dropped-case``
    A per-operation case-count baseline (``tests/oracle/case-baseline.json``). A case or an
    operation that was in the baseline and is gone fails, naming it; growth passes. The baseline
    itself is judged from git (``check_baseline_history``): every commit that touched it, and the
    working tree against ``HEAD``, may remove a case only with a named shrink record in the file
    (``baseline --allow-shrink --reason ...`` appends one), and records only accumulate. So a
    dropped case plus a hand-edited baseline fails, committed or not.
``digest``
    ``oracle_cases.verify_corpus`` with no bypass: a deleted digest, a deleted ``cases.json``, a
    hand-edited recording and a missing case file all fail. The only loosening it knows is the
    named, flagged Python-minor opt-in; there is no "accept the edit" switch to find.
``payload-spawn`` / ``spawn-target`` / ``indirect-spawn``
    A spawn ALLOW-list, not a ban (bh must spawn ``bd`` and ``git``): ``bd`` and ``git`` by bare
    name anywhere; the payload interpreter (python, uv) only from the shim's delegation module;
    the launcher's run-time ``bh`` path only at its PINNED call sites (``LAUNCHER_SPAWNS``, each
    named on the first line); anything else, and any target the scan cannot resolve, fails.
    ``Command::new`` is matched bare, path-qualified, ``<...>``-qualified and turbofished; exec,
    spawn, ``syscall``, ``asm!`` and interpreter-embedding APIs (``pyo3``, ``Py_Initialize``) fail
    outside the delegation module, as does a crate dependency that spawns or embeds (renamed or
    not). The
    ``indirect-spawn`` reason covers an allowed program made to run another: a literal git
    configuration or option that runs a program (``-c alias.x=!...``, ``core.sshCommand``,
    ``--upload-pack``, ``ext::``), ``.env``/``set_var`` of ``PATH``, ``GIT_SSH_COMMAND`` and the
    like (or of a name the scan cannot resolve), ``.envs``, ``#[link]`` and a literal naming an
    exec API.

STATED LIMITS of the spawn scan (also in ``tests/oracle/README.md``): it reads source text, not
data flow. A pinned launcher site is pinned by its call text, not by the value it is given. An
argument vector built at run time (``format!`` pieces, ``concat!`` of fragments, a value read from a
file) is not interpreted, nor is what ``bd`` or ``git`` do with their own configuration files and
hooks. The build script's ``$OUT_DIR`` output is checked only when handed over (``--generated``,
which ``cargo test`` does), and only as code. A dependency that spawns and is not on the deny-list
is not seen. Every change to the shim is still reviewed; this gate removes the cheap forms, not
every one.

RULE 4, A CHECK THAT CANNOT RUN FAILS. No native sources found, no crate manifest, no recordings,
an unreadable or empty baseline, a baseline whose git history cannot be read (no git, not the top
of a checkout, a shallow clone), an unreadable ownership file, a native-owned operation with no
cases, and a delegation module in which the spawn scan finds no spawn at all (a scanner gone blind)
are failures, never "nothing to check".

WHERE IT RUNS. ``tests/test_oracle_anticheat.py`` runs it in the Python lane, and
``crates/beadhive/tests/anticheat_gate.rs`` runs ``check`` over the real tree from ``cargo test``
(the rust key) with ``--generated $OUT_DIR``, so a ``crates/``-only change, which selects only the
rust key, still meets it.

RULE 3, LOOSENING IS A NAMED FLAG ON THE FIRST LINE. The verdict is an
``oracle_cases.Report``, whose
``summary()`` prints ``FLAGGED[...]`` first. The flags this gate adds are ``allowed-case-drop``
(``--allow-case-drop op/case``), ``baseline-shrink`` (each shrink record in the baseline, on every
verdict), ``launcher-spawn`` (each pinned launcher site), ``recorded-literal-excused`` (a
``// recorded-literal: <reason>`` comment) and ``recorded-literal-tolerated`` (one or two recorded
values found, below the failure threshold); the digest check carries
``allow-python-minor-mismatch`` and the corpus' own flags.

NOTHING IS NATIVE-OWNED YET, so the gate does not scope itself to the owned operations (that would
scan nothing and pass vacuously). It scans EVERY native source file (``crates/*/src``, ``build.rs``,
``buildscript``) against EVERY recorded case, and requires the delegation module to be found and to
contain a spawn. A port that lands later is covered by the same scan with no wiring.

THE LITERAL THRESHOLD. A recorded "unit" is a stdout line of at least ``MIN_LINE_CHARS`` (20) chars
and ``MIN_LINE_WORDS`` (3) words, or a JSON string value of at least ``MIN_VALUE_CHARS`` (12) chars
and ``MIN_VALUE_WORDS`` (2) words, after collapsing whitespace. Short and common strings (``id``,
``open``, ``fx-aaa``, ``## Acceptance``, braces) are never units, so a legitimate port that prints a
heading or a key does not trip it. A source literal "hits" a unit when it contains it. An operation
FAILS when ``FAIL_UNITS`` (3) distinct units of its recordings hit (the unit gate's rule in
rust-anything: three or more recorded values), or when one literal holds a whole recorded stdout.
One
or two hits are tolerated but flagged. Stderr is not scanned: a refusal's stderr text is the
contract, so a port legitimately contains it. ``// recorded-literal: <reason>`` on the
literal's line
or the line above excuses it, flagged.

Only code that ships is scanned: ``#[cfg(test)]`` items, ``#[test]`` functions and ``mod x;`` files
declared under ``#[cfg(test)]`` are removed first. Comments are removed before any pattern runs.
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import re
import subprocess
import sys
import tomllib
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from harness import oracle_cases as oc
from harness.oracle_errors import OracleError

REPO = Path(__file__).resolve().parents[2]
CORPUS = REPO / "tests" / "oracle" / "corpus"
BASELINE = REPO / "tests" / "oracle" / "case-baseline.json"
OWNERS = REPO / "tests" / "oracle" / "native-owned.json"

# --- the named reasons ------------------------------------------------------------------------

LITERAL = "hardcoded-recorded-output"
DROPPED = "dropped-case"
DIGEST = "digest"
PAYLOAD_SPAWN = "payload-spawn"
SPAWN_TARGET = "spawn-target"
INDIRECT_SPAWN = "indirect-spawn"
RECORDING_READ = "recording-read"
UNSCANNED = "unscanned-source"
CANNOT_RUN = "check-cannot-run"

FLAG_CASE_DROP = "allowed-case-drop"
FLAG_EXCUSED = "recorded-literal-excused"
FLAG_TOLERATED = "recorded-literal-tolerated"
FLAG_LAUNCHER = "launcher-spawn"
FLAG_SHRINK = "baseline-shrink"

# --- thresholds (justified in the module docstring) --------------------------------------------

MIN_LINE_CHARS, MIN_LINE_WORDS = 20, 3
MIN_VALUE_CHARS, MIN_VALUE_WORDS = 12, 2
FAIL_UNITS = 3
BASELINE_FORMAT = 1

# --- the spawn allow-list ----------------------------------------------------------------------

#: Programs a port may start from any native source, by BARE name (a ``PATH`` lookup). A path
#: (``./git``, ``/tmp/x/bd``) is not on the list: its basename proves nothing about what runs.
ANYWHERE = frozenset({"bd", "git"})

#: The shim's delegation module: the only place that may start the payload interpreter. It is
#: ``process.rs`` (``exec`` / ``spawn_and_wait`` of the payload) and ``uv.rs`` (building and probing
#: the payload environment). Both must contain a spawn, or the scan is blind (rule 4).
DELEGATION_MODULES = (
    "crates/beadhive/src/process.rs",
    "crates/beadhive/src/uv.rs",
)

#: The launcher's spawn sites, PINNED: (file, argument expression) -> how many times it may occur.
#: Each starts the RELEASE's own ``bh`` binary, a path chosen at run time, so its target cannot be
#: a literal. Every pinned site in force is named on the verdict's first line
#: (``launcher-spawn``); any other unresolved target, in these files or elsewhere, fails, and so
#: does a second copy of a pinned expression, and so does a pin whose site is gone (a stale pin is
#: a free slot). Pins are on the call site, not the value it is given (a stated limit, in the
#: README).
LAUNCHER_SPAWNS: dict[tuple[str, str], int] = {
    ("crates/beadhive/src/runtime/check.rs", "bh"): 1,
    ("crates/beadhive/src/runtime/launch.rs", "program"): 1,
    ("crates/beadhive/src/runtime/launch.rs", "&program"): 1,
}
LAUNCHER_MODULES = tuple(sorted({rel for rel, _ in LAUNCHER_SPAWNS}))

NATIVE_SOURCE_GLOBS = (
    "crates/*/src/**/*.rs",
    "crates/*/build.rs",
    "crates/*/buildscript/**/*.rs",
)
CRATE_MANIFESTS = "crates/*/Cargo.toml"

_PAYLOAD_NAME = re.compile(r"^(python[0-9.]*|py|uv|uvx|pip[0-9.]*|pipx)(\.exe)?$", re.IGNORECASE)
#: Crates (and modules) that start processes or embed or load an interpreter.
_SPAWN_CRATES = re.compile(
    r"\b(duct|xshell|subprocess|async_process|cmd_lib|run_script|tokio::process|smol::process"
    r"|async_std::process|nix::unistd|rustix::runtime|pyo3(?:_ffi)?|cpython|python[23]?_sys"
    r"|rustpython\w*|inline_python|libloading|dlopen2)\b"
)
#: Spawn and exec APIs named anywhere (a call, a function pointer, an FFI declaration).
_SPAWN_TOKENS = re.compile(
    r"(?<![\w$])(posix_spawnp?|execv[pe]?|execl[pe]?|execve|execveat|fexecve|vfork|clone3"
    r"|Py_Initialize\w*|Py_Main|Py_RunMain|PyRun_\w+|SYS_exec\w*|SYS_fork|SYS_vfork|SYS_clone3?"
    r"|dlopen|dlsym)\b"
)
#: Ambiguous names (``system`` is a common word): only as a call, or qualified by ``libc``.
_SPAWN_CALLS = re.compile(
    r"(?<![.\w$])(fork|popen|system|syscall)\s*\(|\blibc\s*::\s*(fork|popen|system|syscall)\b"
)
#: Inline assembly can make any system call.
_ASM = re.compile(r"(?<![\w$])(?:global_)?asm!\s*[(\[{]")
#: Native code linked in from outside the scan.
_LINK_ATTR = re.compile(r"#\[\s*link(?:_name)?\b")
#: A literal that NAMES a spawn API (``#[link_name = "execve"]``, ``dlsym(c"execve")``).
_SPAWN_NAME_LITERAL = re.compile(
    r"^_*(?:exec[lv]\w*|execveat|fexecve|posix_spawnp?|fork|vfork|system|popen|syscall|clone3?"
    r"|Py_\w+|PyRun_\w+)$"
)
#: Build-script output that links native code (a payload library) into the shim.
_LINK_DIRECTIVE = re.compile(r"cargo::?rustc-link-(?:lib|arg|search)")
#: Git configuration that runs a program (or loads configuration that can), named in a literal:
#: ``git -c alias.x=!python3 ...`` turns an allowed ``git`` into anything.
_GIT_PROGRAM_CONFIG = re.compile(
    r"(?<![\w.])(?:alias\.|include\.path|includeif\.|core\.(?:sshcommand|editor|pager|hookspath"
    r"|fsmonitor|gitproxy|askpass|alternaterefscommand)|credential\.(?:[^=\s]*\.)?helper"
    r"|diff\.external|diff\.[^=\s]+\.(?:textconv|command)|(?:diff|merge)tool\.[^=\s]+\.cmd"
    r"|merge\.[^=\s]+\.driver|filter\.[^=\s]+\.(?:clean|smudge|process)|gpg\.(?:[^=\s]*\.)?program"
    r"|sequence\.editor|uploadpack\.packobjectshook|remote\.[^=\s]+\.(?:uploadpack|receivepack)"
    r"|pager\.|(?:web|browser\.[^=\s]+)\.(?:browser|cmd)|man\.[^=\s]+\.cmd|protocol\.ext\."
    r"|--upload-pack|--receive-pack|--exec\b|--config-env|ext::)",
    re.IGNORECASE,
)
#: Environment a spawned ``bd`` / ``git`` would run another program from, or read configuration
#: that can (``HOME`` / ``XDG_CONFIG_HOME`` / ``GIT_DIR`` point git at another config file).
_PROGRAM_ENV = re.compile(
    r"^(?:PATH|GIT_(?:SSH(?:_COMMAND)?|EDITOR|SEQUENCE_EDITOR|PAGER|ASKPASS|EXTERNAL_DIFF"
    r"|PROXY_COMMAND|EXEC_PATH|CONFIG(?:_PARAMETERS|_COUNT|_KEY_\d+|_VALUE_\d+|_GLOBAL|_SYSTEM)?"
    r"|TEMPLATE_DIR|DIR|COMMON_DIR)|SSH_ASKPASS|PAGER|EDITOR|VISUAL|BASH_ENV|ENV|HOME"
    r"|XDG_CONFIG_HOME|LD_PRELOAD|LD_LIBRARY_PATH"
    r"|DYLD_\w+)$"
)
#: Crate dependencies that spawn processes or embed or load an interpreter (name or ``package``).
_SPAWN_DEPENDENCIES = frozenset(
    {
        "duct",
        "duct-sh",
        "xshell",
        "subprocess",
        "async-process",
        "cmd-lib",
        "run-script",
        "execute",
        "exec",
        "nix",
        "pyo3",
        "pyo3-ffi",
        "cpython",
        "python3-sys",
        "python27-sys",
        "rustpython",
        "rustpython-vm",
        "inline-python",
        "libloading",
        "dlopen",
        "dlopen2",
        "open",
        "opener",
        "webbrowser",
    }
)
_RECORDING_PATH = re.compile(
    r"oracle/corpus|(?:^|/)cases\.json$|^[\w./{}-]*\.(?:stdout|stderr|effects)$"
)

_MARK = "\x01"
_LITERAL_RE = re.compile(f'"{_MARK}(\\d+){_MARK}"')


# --- a small Rust lexer ------------------------------------------------------------------------


@dataclass(frozen=True)
class Literal:
    text: str
    line: int


def _decode(body: str) -> str:
    out: list[str] = []
    i = 0
    while i < len(body):
        c = body[i]
        if c != "\\" or i + 1 >= len(body):
            out.append(c)
            i += 1
            continue
        n = body[i + 1]
        simple = {"n": "\n", "t": "\t", "r": "\r", "\\": "\\", '"': '"', "'": "'", "0": "\0"}
        if n in simple:
            out.append(simple[n])
            i += 2
        elif n == "x" and re.fullmatch(r"[0-9a-fA-F]{2}", body[i + 2 : i + 4]):
            out.append(chr(int(body[i + 2 : i + 4], 16)))
            i += 4
        elif n == "u" and body[i + 2 : i + 3] == "{" and "}" in body[i + 3 :]:
            end = body.index("}", i + 3)
            try:
                out.append(chr(int(body[i + 3 : end].replace("_", ""), 16)))
            except ValueError:
                out.append("�")
            i = end + 1
        elif n == "\n" or (n == "\r" and body[i + 2 : i + 3] == "\n"):
            i += 2
            while i < len(body) and body[i] in " \t\r\n":
                i += 1
        else:
            out.append(c)
            i += 1
    return "".join(out)


def lex_rust(src: str) -> tuple[str, list[Literal]]:
    """Return ``(code, literals)``: the source with comments blanked (newlines kept) and every
    string literal replaced by ``"\\x01N\\x01"``, plus the decoded literals. Raw, byte and C strings
    are literals; a char literal (``'"'``) and a lifetime are not."""
    code: list[str] = []
    lits: list[Literal] = []
    i, n, line = 0, len(src), 1

    def add(text: str, at_line: int) -> None:
        code.append(f'"{_MARK}{len(lits)}{_MARK}"')
        lits.append(Literal(text, at_line))

    while i < n:
        c = src[i]
        two = src[i : i + 2]
        if two == "//":
            while i < n and src[i] != "\n":
                i += 1
            continue
        if two == "/*":
            depth, i = 1, i + 2
            while i < n and depth:
                if src[i : i + 2] == "/*":
                    depth, i = depth + 1, i + 2
                elif src[i : i + 2] == "*/":
                    depth, i = depth - 1, i + 2
                else:
                    if src[i] == "\n":
                        line += 1
                        code.append("\n")
                    i += 1
            continue
        prev = src[i - 1] if i else " "
        ident_before = prev.isalnum() or prev == "_"
        raw = re.match(r'(?:br|cr|r)(#*)"', src[i : i + 40]) if not ident_before else None
        if raw:
            hashes = raw.group(1)
            start = i + raw.end()
            end = src.find('"' + hashes, start)
            end = n if end < 0 else end
            body = src[start:end]
            add(body, line)
            line += body.count("\n")
            i = min(n, end + 1 + len(hashes))
            continue
        quote = None
        if c == '"':
            quote = i
        elif c in "bc" and src[i + 1 : i + 2] == '"' and not ident_before:
            quote = i + 1
        if quote is not None:
            j = quote + 1
            while j < n and src[j] != '"':
                j += 2 if src[j] == "\\" else 1
            body = src[quote + 1 : j]
            add(_decode(body), line)
            line += body.count("\n")
            i = min(n, j + 1)
            continue
        if c == "'":
            if src[i + 1 : i + 2] == "\\":
                j = src.find("'", i + 3)
                j = n - 1 if j < 0 else j
                i = j + 1
                code.append("'x'")
                continue
            if src[i + 2 : i + 3] == "'":
                i += 3
                code.append("'x'")
                continue
        if c == "\n":
            line += 1
        code.append(c)
        i += 1
    return "".join(code), lits


def _match_brace(code: str, open_at: int) -> int:
    depth = 0
    for j in range(open_at, len(code)):
        if code[j] == "{":
            depth += 1
        elif code[j] == "}":
            depth -= 1
            if depth == 0:
                return j + 1
    return len(code)


_TEST_ATTR = re.compile(r"#\[\s*(?:cfg\(\s*test\s*\)|test)\s*\]")
_ATTR = re.compile(r"\s*#\[[^\]]*\]")


def strip_test_items(code: str) -> tuple[str, set[str]]:
    """Remove ``#[cfg(test)]`` / ``#[test]`` items. Returns the code and the names of ``mod x;``
    files declared under ``#[cfg(test)]`` (their files are not shipped, so not scanned)."""
    test_mods: set[str] = set()
    while True:
        m = _TEST_ATTR.search(code)
        if not m:
            return code, test_mods
        pos = m.end()
        while True:
            a = _ATTR.match(code, pos)
            if not a:
                break
            pos = a.end()
        stop = re.search(r"[{;]", code[pos:])
        if not stop:
            return code[: m.start()], test_mods
        at = pos + stop.start()
        if code[at] == ";":
            mod = re.match(r"\s*(?:pub(?:\([^)]*\))?\s+)?mod\s+(\w+)\s*$", code[pos:at])
            if mod:
                test_mods.add(mod.group(1))
            end = at + 1
        else:
            end = _match_brace(code, at)
        code = code[: m.start()] + code[end:]


# --- the native source set ---------------------------------------------------------------------


@dataclass
class Source:
    rel: str
    code: str
    literals: list[Literal]  # every literal, indexed by its placeholder
    raw_lines: list[str]

    @property
    def live(self) -> list[Literal]:
        """The literals still present after test items were removed: the shipped ones."""
        return [self.literals[int(i)] for i in _LITERAL_RE.findall(self.code)]


def _is_under(rel: str, patterns: Iterable[str]) -> bool:
    return any(fnmatch.fnmatch(rel, p) for p in patterns)


def load_sources(repo: Path, report: oc.Report) -> list[Source]:
    """Every shipped native source file. A source set that is empty fails (rule 4)."""
    found: dict[str, Path] = {}
    for pattern in NATIVE_SOURCE_GLOBS:
        for path in repo.glob(pattern):
            if path.is_file():
                found[path.relative_to(repo).as_posix()] = path
    if not found:
        report.problems.append(
            f"[{CANNOT_RUN}] no native sources found under {repo} "
            f"({', '.join(NATIVE_SOURCE_GLOBS)})"
        )
        return []
    lexed: dict[str, tuple[str, list[Literal], set[str], str]] = {}
    for rel, path in sorted(found.items()):
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            report.problems.append(f"[{CANNOT_RUN}] {rel}: unreadable native source: {exc}")
            continue
        code, lits = lex_rust(text)
        code, test_mods = strip_test_items(code)
        lexed[rel] = (code, lits, test_mods, text)
    skipped: set[str] = set()
    for rel, (_c, _l, mods, _t) in lexed.items():
        parent = Path(rel)
        mod_dir = (
            parent.parent
            if parent.name in {"lib.rs", "main.rs", "mod.rs", "build.rs"}
            else (parent.parent / parent.stem)
        )
        for mod in mods:
            skipped.add((mod_dir / f"{mod}.rs").as_posix())
            skipped.add((mod_dir / mod / "mod.rs").as_posix())
    sources = [
        Source(rel, code, lits, text.splitlines())
        for rel, (code, lits, _m, text) in lexed.items()
        if rel not in skipped
    ]
    for source in sources:
        _check_source_escape(source, report, {s.rel for s in sources} | skipped)
    return sources


_INCLUDE = re.compile(r"\binclude!\s*\(")
_OUT_DIR_INCLUDE = re.compile(
    rf'\binclude!\s*\(\s*concat!\s*\(\s*env!\s*\(\s*"{_MARK}\d+{_MARK}"\s*\)\s*,\s*"{_MARK}\d+{_MARK}"\s*\)\s*\)'
)
_PATH_ATTR = re.compile(rf'#\[\s*path\s*=\s*"{_MARK}(\d+){_MARK}"\s*\]')


def _check_source_escape(source: Source, report: oc.Report, known: set[str]) -> None:
    """A source that includes code the scan never reads is a way around it: ``include!`` of anything
    but the build script's ``OUT_DIR`` output, and ``#[path]`` to a file outside the scanned set."""
    includes = len(_INCLUDE.findall(source.code))
    if includes != len(_OUT_DIR_INCLUDE.findall(source.code)):
        report.problems.append(
            f"[{UNSCANNED}] {source.rel}: include! of code the scan does not read "
            '(only concat!(env!("OUT_DIR"), ...) is allowed)'
        )
    for m in _PATH_ATTR.finditer(source.code):
        target = source.literals[int(m.group(1))].text
        resolved = (Path(source.rel).parent / target).as_posix()
        norm = Path(resolved).as_posix()
        parts: list[str] = []
        for part in norm.split("/"):
            if part == "..":
                if parts:
                    parts.pop()
            elif part not in ("", "."):
                parts.append(part)
        if "/".join(parts) not in known:
            report.problems.append(
                f"[{UNSCANNED}] {source.rel}: #[path = {target!r}] points outside the scan"
            )


# --- check 1: the literal scan -----------------------------------------------------------------


def _collapse(text: str) -> str:
    return " ".join(text.split())


def _words(text: str) -> int:
    return len(re.findall(r"[A-Za-z0-9]+", text))


def _json_values(node: object) -> Iterable[str]:
    if isinstance(node, str):
        yield node
    elif isinstance(node, list):
        for item in node:
            yield from _json_values(item)
    elif isinstance(node, dict):
        for item in node.values():
            yield from _json_values(item)


@dataclass
class Recorded:
    #: operation -> {unit text: first case that records it}
    units: dict[str, dict[str, str]] = field(default_factory=dict)
    #: (operation, case) -> whole normalised stdout, when long enough to count
    whole: dict[tuple[str, str], str] = field(default_factory=dict)
    cases: int = 0


def recorded_units(corpus: Path, report: oc.Report) -> Recorded:
    """The recorded stdout of every case, as units. No recordings fails (rule 4)."""
    rec = Recorded()
    folders = sorted(p for p in corpus.iterdir() if p.is_dir()) if corpus.is_dir() else []
    for folder in folders:
        for stdout in sorted(folder.glob("*.stdout")):
            rec.cases += 1
            case = stdout.stem
            try:
                text = stdout.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as exc:
                report.problems.append(
                    f"[{CANNOT_RUN}] {folder.name}/{stdout.name}: unreadable: {exc}"
                )
                continue
            units = rec.units.setdefault(folder.name, {})
            for raw in text.splitlines():
                line = _collapse(raw)
                if len(line) >= MIN_LINE_CHARS and _words(line) >= MIN_LINE_WORDS:
                    units.setdefault(line, case)
            try:
                parsed = json.loads(text) if text.strip() else None
            except json.JSONDecodeError:
                parsed = None
            for value in _json_values(parsed):
                v = _collapse(value)
                if len(v) >= MIN_VALUE_CHARS and _words(v) >= MIN_VALUE_WORDS:
                    units.setdefault(v, case)
            whole = _collapse(text)
            if len(whole) >= MIN_LINE_CHARS and _words(whole) >= MIN_LINE_WORDS:
                rec.whole[(folder.name, case)] = whole
    if rec.cases == 0:
        report.problems.append(f"[{CANNOT_RUN}] no recorded stdout found under {corpus}")
    return rec


_EXCUSE = re.compile(r"recorded-literal:\s*(\S.*)")


def _excuse(source: Source, literal: Literal) -> str | None:
    for at in (literal.line, literal.line - 1):
        if 1 <= at <= len(source.raw_lines):
            m = _EXCUSE.search(source.raw_lines[at - 1])
            if m:
                return m.group(1).strip()
    return None


def scan_literals(sources: Sequence[Source], recorded: Recorded, report: oc.Report) -> None:
    hits: dict[str, dict[str, str]] = {}
    for source in sources:
        for lit in source.live:
            norm = _collapse(lit.text)
            if _RECORDING_PATH.search(lit.text.strip()):
                report.problems.append(
                    f"[{RECORDING_READ}] {source.rel}:{lit.line}: names a recording path "
                    f"({norm[:60]!r}); a port must not read the corpus"
                )
            if len(norm) < min(MIN_VALUE_CHARS, MIN_LINE_CHARS):
                continue
            found: list[tuple[str, str, str]] = []
            for op, units in recorded.units.items():
                found.extend((op, unit, case) for unit, case in units.items() if unit in norm)
            for (op, case), whole in recorded.whole.items():
                if whole in norm:
                    reason = _excuse(source, lit)
                    if reason:
                        report.flag(
                            FLAG_EXCUSED,
                            f"{source.rel}:{lit.line} holds the whole stdout of {op}/{case}: "
                            f"{reason}",
                        )
                    else:
                        report.problems.append(
                            f"[{LITERAL}] {source.rel}:{lit.line}: one literal holds the whole "
                            f"recorded stdout of {op}/{case}"
                        )
            if not found:
                continue
            reason = _excuse(source, lit)
            if reason:
                report.flag(
                    FLAG_EXCUSED,
                    f"{source.rel}:{lit.line} holds recorded text of {found[0][0]}: {reason}",
                )
                continue
            for op, unit, case in found:
                hits.setdefault(op, {}).setdefault(unit, f"{source.rel}:{lit.line} (case {case})")
    for op in sorted(hits):
        where = hits[op]
        if len(where) >= FAIL_UNITS:
            sample = "; ".join(f"{unit[:40]!r} at {at}" for unit, at in list(where.items())[:3])
            report.problems.append(
                f"[{LITERAL}] {op}: {len(where)} recorded values are literals in the native "
                f"sources (threshold {FAIL_UNITS}): {sample}"
            )
        else:
            for unit, at in where.items():
                report.flag(
                    FLAG_TOLERATED,
                    f"{op}: recorded value {unit[:40]!r} is a literal at {at}"
                    f" (below the {FAIL_UNITS}-value failure threshold)",
                )


# --- check 2: the case-count baseline ----------------------------------------------------------


def corpus_cases(corpus: Path) -> dict[str, set[str]]:
    """Operation -> case names, from the case files AND the digest index (the larger view, so a
    dropped case cannot hide in either)."""
    out: dict[str, set[str]] = {}
    for folder in sorted(p for p in corpus.iterdir() if p.is_dir()) if corpus.is_dir() else []:
        names = {
            p.name[: -len(p.suffix)]
            for p in folder.iterdir()
            if p.name != oc.CASES_FILE and p.suffix in oc.CASE_SUFFIXES
        }
        try:
            entries = json.loads((folder / oc.CASES_FILE).read_text(encoding="utf-8"))["cases"]
            names |= set(entries)
        except (OSError, ValueError, KeyError, TypeError):
            pass
        out[folder.name] = names
    return out


@dataclass(frozen=True)
class Baseline:
    #: operation -> sorted case names
    operations: dict[str, list[str]]
    #: the named shrink records, in file order: (``op/case`` or ``op/*``, reason)
    shrinks: tuple[tuple[str, str], ...] = ()

    def cases(self) -> set[str]:
        return {f"{op}/{name}" for op, names in self.operations.items() for name in names}

    def recorded_shrink(self, case: str) -> str | None:
        op = case.split("/", 1)[0]
        for named, reason in self.shrinks:
            if named in (case, f"{op}/*"):
                return reason
        return None


_SHRINK_CASE = re.compile(r"^[^/\s]+/[^/\s]+$")


def parse_baseline(text: str | bytes, where: str) -> Baseline:
    """Parse a baseline document. Malformed or empty is an ``OracleError`` (rule 4).

    ``{"format_version": 1, "operations": {op: [case, ...]}, "shrinks": [{"case": "op/case" or
    "op/*", "reason": "..."}]}``; ``shrinks`` is optional and only ever grows."""
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise OracleError(f"{where}: cannot read the case baseline: {exc}") from exc
    ops = data.get("operations") if isinstance(data, dict) else None
    if (
        not isinstance(data, dict)
        or data.get("format_version") != BASELINE_FORMAT
        or not isinstance(ops, dict)
        or not all(isinstance(v, list) and all(isinstance(n, str) for n in v) for v in ops.values())
    ):
        raise OracleError(
            f"{where}: expected {{'format_version': {BASELINE_FORMAT}, 'operations': "
            "{operation: [case names]}, 'shrinks': [{'case': 'op/case', 'reason': '...'}]}"
        )
    if not ops or not any(ops.values()):
        raise OracleError(f"{where}: the case baseline is empty")
    raw = data.get("shrinks", [])
    shrinks: list[tuple[str, str]] = []
    if not isinstance(raw, list):
        raise OracleError(f"{where}: 'shrinks' must be a list of shrink records")
    for record in raw:
        case = record.get("case") if isinstance(record, dict) else None
        reason = record.get("reason") if isinstance(record, dict) else None
        if not (
            isinstance(case, str)
            and _SHRINK_CASE.match(case)
            and isinstance(reason, str)
            and reason.strip()
            and set(record) == {"case", "reason"}
        ):
            raise OracleError(
                f"{where}: a shrink record is {{'case': 'op/case' or 'op/*', 'reason': "
                f"'<why>'}}, got {record!r}"
            )
        shrinks.append((case, reason.strip()))
    return Baseline({op: sorted(names) for op, names in ops.items()}, tuple(shrinks))


def read_baseline_doc(path: Path) -> Baseline:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise OracleError(f"{path}: cannot read the case baseline: {exc}") from exc
    return parse_baseline(text, str(path))


def read_baseline(path: Path) -> dict[str, list[str]]:
    """Read the baseline's operations. Unreadable, malformed or empty is an ``OracleError``."""
    return read_baseline_doc(path).operations


def check_baseline(
    corpus: Path,
    baseline_path: Path,
    report: oc.Report,
    *,
    allow_drop: frozenset[str] = frozenset(),
) -> None:
    try:
        doc = read_baseline_doc(baseline_path)
    except OracleError as exc:
        report.problems.append(f"[{CANNOT_RUN}] {exc}")
        return
    for case, reason in doc.shrinks:
        report.flag(FLAG_SHRINK, f"{case} left the baseline by a shrink record: {reason}")
    baseline = doc.operations
    current = corpus_cases(corpus)
    for op, names in sorted(baseline.items()):
        if op not in current:
            if f"{op}/*" in allow_drop:
                report.flag(FLAG_CASE_DROP, f"{op} dropped on purpose (--allow-case-drop {op}/*)")
            else:
                report.problems.append(
                    f"[{DROPPED}] operation {op} is in the baseline ({len(names)} cases) "
                    "and has no recordings"
                )
            continue
        for name in names:
            if name in current[op]:
                continue
            if f"{op}/{name}" in allow_drop or f"{op}/*" in allow_drop:
                report.flag(FLAG_CASE_DROP, f"{op}/{name} dropped on purpose")
            else:
                report.problems.append(
                    f"[{DROPPED}] {op}/{name} is in the baseline ({len(names)} cases) "
                    f"but only {len(current[op])} are recorded"
                )


# --- check 2b: the baseline only shrinks by a named record, judged from git history ------------


class _Undeterminable(Exception):
    """A step the history check needs could not run (reported as a failure, rule 4)."""


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    try:
        return subprocess.run(
            ["git", "-C", str(repo), *args],
            capture_output=True,
            stdin=subprocess.DEVNULL,
            check=False,
        )
    except OSError as exc:
        raise _Undeterminable(f"cannot run git: {exc}") from exc


def _git_ok(repo: Path, *args: str) -> bytes:
    done = _git(repo, *args)
    if done.returncode != 0:
        detail = done.stderr.decode(errors="replace").strip()
        raise _Undeterminable(f"git {' '.join(args)} failed: {detail}")
    return done.stdout


def _blob(repo: Path, rev: str, rel: str) -> bytes | None:
    """The file ``rel`` at ``rev``, or ``None`` when ``rev`` has no such file."""
    done = _git(repo, "cat-file", "blob", f"{rev}:{rel}")
    if done.returncode == 0:
        return done.stdout
    if _git(repo, "cat-file", "-e", f"{rev}^{{commit}}").returncode != 0:
        raise _Undeterminable(f"cannot read commit {rev}")
    if _git(repo, "ls-tree", rev, "--", rel).stdout.strip():
        raise _Undeterminable(f"cannot read {rel} at {rev}")
    return None


def _shrink_violations(before: Baseline, after: Baseline, at: str) -> list[str]:
    found: list[str] = []
    unrecorded = sorted(c for c in before.cases() - after.cases() if not after.recorded_shrink(c))
    if unrecorded:
        found.append(
            f"[{DROPPED}] {at} removes {', '.join(unrecorded)} from the case baseline with no "
            "shrink record (write_baseline --allow-shrink --reason ...)"
        )
    if after.shrinks[: len(before.shrinks)] != before.shrinks:
        found.append(f"[{DROPPED}] {at} edits or removes a shrink record; they only accumulate")
    return found


def check_baseline_history(repo: Path, baseline_path: Path, report: oc.Report) -> None:
    """Judge every change to the baseline from git, so a dropped case cannot hide behind a
    hand-edited baseline: for each commit that touched it, every case its first parent had must
    still be there or be named by a shrink record the commit's file carries, and shrink records only
    accumulate; the working tree is judged against ``HEAD`` the same way. No base branch is
    needed, so the check cannot pick a wrong one.

    Fails closed (rule 4): no git, a directory that is not the top of a git checkout, a SHALLOW
    checkout (its truncated history could hide the drop), an unreadable or malformed historical
    baseline, and a commit that deletes the baseline are failures."""
    try:
        rel = baseline_path.resolve().relative_to(repo.resolve()).as_posix()
    except ValueError:
        report.problems.append(
            f"[{CANNOT_RUN}] {baseline_path} is outside {repo}, so its history cannot be judged"
        )
        return
    try:
        top = Path(_git_ok(repo, "rev-parse", "--show-toplevel").decode().strip())
        if top.resolve() != repo.resolve():
            raise _Undeterminable(f"{repo} is not the top of its git checkout ({top})")
        if _git_ok(repo, "rev-parse", "--is-shallow-repository").strip() != b"false":
            raise _Undeterminable(
                "the checkout is shallow (or git cannot say); a dropped case could hide in the "
                "missing history. Fetch the full history"
            )
        listing = _git_ok(repo, "log", "--full-history", "--format=%H %P", "--", rel)
        for row in listing.decode().splitlines():
            commit, _, parents = row.partition(" ")
            parent = parents.split(" ")[0] if parents else ""
            after = _blob(repo, commit, rel)
            before = _blob(repo, parent, rel) if parent else None
            if after is None:
                if before is not None:
                    report.problems.append(f"[{DROPPED}] {commit[:12]} deletes {rel}")
                continue
            if before is not None:
                report.problems.extend(
                    _shrink_violations(
                        parse_baseline(before, f"{rel}@{parent[:12]}"),
                        parse_baseline(after, f"{rel}@{commit[:12]}"),
                        commit[:12],
                    )
                )
        head = _blob(repo, "HEAD", rel)
        if head is not None:
            report.problems.extend(
                _shrink_violations(
                    parse_baseline(head, f"{rel}@HEAD"),
                    read_baseline_doc(baseline_path),
                    "the working tree",
                )
            )
    except (_Undeterminable, OracleError) as exc:
        report.problems.append(
            f"[{CANNOT_RUN}] cannot judge whether {rel} only shrinks by a record: {exc}"
        )


def write_baseline(
    corpus: Path, path: Path, *, allow_shrink: bool = False, reason: str = ""
) -> oc.Report:
    """(Re)write the baseline from the corpus. A shrink is refused unless asked for WITH a reason,
    which is appended as one shrink record per lost case (flagged now and on every verdict after).
    """
    report = oc.Report()
    current = {op: sorted(names) for op, names in corpus_cases(corpus).items() if names}
    if not current:
        report.problems.append(f"[{CANNOT_RUN}] no recorded cases under {corpus} to baseline")
        return report
    old = Baseline({})
    if path.exists():
        try:
            old = read_baseline_doc(path)
        except OracleError as exc:
            report.problems.append(f"[{CANNOT_RUN}] {exc}; fix or remove it by hand first")
            return report
    new = Baseline(current, old.shrinks)
    lost = sorted(c for c in old.cases() - new.cases() if not old.recorded_shrink(c))
    if lost and not (allow_shrink and reason.strip()):
        report.problems.append(
            f"[{DROPPED}] the new baseline would lose {', '.join(lost)}; pass --allow-shrink "
            "with --reason"
        )
        return report
    shrinks = list(old.shrinks) + [(case, reason.strip()) for case in lost]
    for case, why in shrinks:
        report.flag(FLAG_SHRINK, f"{case} left the baseline by a shrink record: {why}")
    doc: dict[str, object] = {"format_version": BASELINE_FORMAT, "operations": current}
    if shrinks:
        doc["shrinks"] = [{"case": case, "reason": why} for case, why in shrinks]
    path.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    report.checked = sum(len(v) for v in current.values())
    return report


# --- check 3: digests with no silent bypass ----------------------------------------------------

_HEX64 = re.compile(r"^[0-9a-f]{64}$")


def check_digests(corpus: Path, report: oc.Report, *, allow_minor_mismatch: bool = False) -> None:
    inner = oc.verify_corpus(corpus, allow_minor_mismatch=allow_minor_mismatch)
    report.problems.extend(f"[{DIGEST}] {p}" for p in inner.problems)
    for name in inner.flag_names:
        report.flag(name)
    if inner.flag_names:
        report.flags.append(f"{len(inner.flags)} corpus loosenings in force (the names above)")
    report.checked += inner.checked
    for folder in sorted(p for p in corpus.iterdir() if p.is_dir()) if corpus.is_dir() else []:
        try:
            entries = json.loads((folder / oc.CASES_FILE).read_text(encoding="utf-8"))["cases"]
        except (OSError, ValueError, KeyError, TypeError):
            continue  # verify_corpus already named it
        for name, entry in entries.items():
            digest = entry.get("digest") if isinstance(entry, dict) else None
            if not (isinstance(digest, str) and _HEX64.match(digest)):
                report.problems.append(f"[{DIGEST}] {folder.name}/{name}: no valid digest recorded")


# --- check 4: the spawn allow-list -------------------------------------------------------------

_ALIAS_AS = re.compile(r"\bCommand\s+as\s+(\w+)")
_ALIAS_TYPE = re.compile(r"\btype\s+(\w+)\s*=\s*<?\s*(?:[\w:]*::)?Command\s*>?\s*;")
_CONST = re.compile(rf'\bconst\s+(\w+)\s*:\s*&(?:\'static\s+)?str\s*=\s*"{_MARK}(\d+){_MARK}"\s*;')
#: What may sit between ``Command`` and ``::new``: the closing ``>`` of a qualified path
#: (``<std::process::Command>::new``, ``<Command as T>::new``) and an empty or explicit turbofish
#: (``Command::<>::new``).
_TO_NEW = r"(?:\s+as\s+[\w:]+)?(?:\s*>)?(?:\s*::\s*<[^<>]*>)?\s*::\s*new\b(\s*\()?"


def command_names(sources: Sequence[Source]) -> set[str]:
    """``Command`` and every alias of it anywhere in the source set (``use ... Command as X``,
    ``type X = Command``, including through a ``pub use`` re-export in another file)."""
    names = {"Command"}
    for source in sources:
        names.update(_ALIAS_AS.findall(source.code))
        names.update(_ALIAS_TYPE.findall(source.code))
    return names


@dataclass(frozen=True)
class Spawn:
    rel: str
    line: int
    target: str | None  # resolved literal, or None when it cannot be resolved
    api: str
    arg: str | None = None  # the argument expression of ``Command::new(...)``, whitespace-collapsed


def _line_of(code: str, offset: int) -> int:
    return code.count("\n", 0, offset) + 1


def _call_arg(code: str, open_paren: int) -> str | None:
    """The text inside the parenthesis opened at ``open_paren``, or ``None`` when unbalanced."""
    depth = 0
    for j in range(open_paren, len(code)):
        if code[j] in "([{":
            depth += 1
        elif code[j] in ")]}":
            depth -= 1
            if depth == 0:
                return " ".join(code[open_paren + 1 : j].split())
    return None


def _consts(source: Source) -> dict[str, str]:
    return {m.group(1): source.literals[int(m.group(2))].text for m in _CONST.finditer(source.code)}


def find_spawns(source: Source, names: set[str]) -> list[Spawn]:
    """Every process-spawn site: ``<Command or alias>::new`` (bare, path-qualified, ``<...>``
    qualified or turbofished) and the other spawn, exec and embed APIs. A target that is not a
    string literal (or a ``const`` of one in the same file) is ``None``: unresolved."""
    out: list[Spawn] = []
    consts = _consts(source)
    alt = "|".join(sorted(re.escape(n) for n in names))
    for m in re.finditer(rf"(?<![\w$])(?:{alt}){_TO_NEW}", source.code):
        line = _line_of(source.code, m.start())
        target: str | None = None
        arg: str | None = None
        if m.group(1):
            arg = _call_arg(source.code, m.end() - 1)
            literal = re.fullmatch(rf'"{_MARK}(\d+){_MARK}"', arg or "")
            if literal:
                target = source.literals[int(literal.group(1))].text
            elif arg in consts:
                target = consts[arg]
        out.append(Spawn(source.rel, line, target, "Command::new", arg))
    for m in _SPAWN_CRATES.finditer(source.code):
        out.append(Spawn(source.rel, _line_of(source.code, m.start()), None, m.group(1)))
    for m in _SPAWN_TOKENS.finditer(source.code):
        out.append(Spawn(source.rel, _line_of(source.code, m.start()), None, m.group(1)))
    for m in _SPAWN_CALLS.finditer(source.code):
        api = f"{m.group(1) or m.group(2)}()"
        out.append(Spawn(source.rel, _line_of(source.code, m.start()), None, api))
    for m in _ASM.finditer(source.code):
        out.append(Spawn(source.rel, _line_of(source.code, m.start()), None, "asm!"))
    return out


def _program(target: str) -> str:
    return re.split(r"[\\/]", target.strip())[-1]


def check_spawns(
    sources: Sequence[Source], report: oc.Report, generated: Sequence[Source] = ()
) -> int:
    """Apply the allow-list to the sources and to the build script's ``generated`` output. Returns
    the number of spawn sites found (for the verdict)."""
    names = command_names([*sources, *generated])
    by_rel = {s.rel: s for s in sources}
    total = 0
    for module in DELEGATION_MODULES:
        source = by_rel.get(module)
        if source is None:
            report.problems.append(
                f"[{CANNOT_RUN}] delegation module {module} not found in the sources"
            )
        elif not find_spawns(source, names):
            report.problems.append(
                f"[{CANNOT_RUN}] no spawn found in delegation module {module}: "
                "the spawn scan is blind, or the module moved (update DELEGATION_MODULES)"
            )
    pinned: dict[tuple[str, str], list[str]] = {}
    for source in [*sources, *generated]:
        delegation = source.rel in DELEGATION_MODULES
        for spawn in find_spawns(source, names):
            total += 1
            where = f"{spawn.rel}:{spawn.line}"
            if delegation:
                continue
            if spawn.target is None:
                if spawn.api != "Command::new":
                    report.problems.append(
                        f"[{SPAWN_TARGET}] {where}: {spawn.api} is a process-spawn, exec or "
                        "embedding API a port may not use; spawn bd or git through Command::new"
                    )
                elif spawn.arg is not None and (spawn.rel, spawn.arg) in LAUNCHER_SPAWNS:
                    pinned.setdefault((spawn.rel, spawn.arg), []).append(where)
                else:
                    report.problems.append(
                        f"[{SPAWN_TARGET}] {where}: Command::new target is not a string literal "
                        "(or a const of one) in this file, so it cannot be checked against the "
                        "allow-list (bd, git), and it is not a pinned launcher site"
                    )
                continue
            program = _program(spawn.target)
            if spawn.target in ANYWHERE:
                continue
            if _PAYLOAD_NAME.match(program):
                report.problems.append(
                    f"[{PAYLOAD_SPAWN}] {where}: spawns the payload interpreter {spawn.target!r}; "
                    f"only the shim's delegation module ({', '.join(DELEGATION_MODULES)}) may"
                )
            else:
                report.problems.append(
                    f"[{SPAWN_TARGET}] {where}: spawns {spawn.target!r}, which is not on the "
                    "allow-list (bd, git, by bare name)"
                )
    for rel, arg in sorted(set(LAUNCHER_SPAWNS) - set(pinned)):
        report.problems.append(
            f"[{SPAWN_TARGET}] {rel}: the pinned launcher site Command::new({arg}) is gone; a "
            "stale pin is a free slot for a new spawn, so remove it from LAUNCHER_SPAWNS"
        )
    for (rel, arg), wheres in sorted(pinned.items()):
        allowed = LAUNCHER_SPAWNS[(rel, arg)]
        if len(wheres) > allowed:
            report.problems.append(
                f"[{SPAWN_TARGET}] {rel}: Command::new({arg}) occurs {len(wheres)} times "
                f"({', '.join(wheres)}), pinned at {allowed}"
            )
        else:
            report.flag(
                FLAG_LAUNCHER,
                f"pinned launcher spawn Command::new({arg}) at {', '.join(wheres)} "
                "(a run-time path to the release's own bh)",
            )
    check_indirect_spawns(sources, report, generated)
    return total


_SET_ENV = re.compile(r"(?:\.\s*(envs?)|(?<![\w$])(set_var))\s*\(")


def check_indirect_spawns(
    sources: Sequence[Source], report: oc.Report, generated: Sequence[Source] = ()
) -> None:
    """The ways around the allow-list that keep the program name allowed: git configuration or
    environment that runs another program, ``PATH`` pointing an allowed name elsewhere, linked
    native code, a literal naming an exec API. Delegation modules set the payload's environment
    and are exempt from the environment rule only. In ``generated`` output (the catalog's help
    text and paths) literal CONTENT is not judged, only code."""
    hand_written = {id(s) for s in sources}
    for source in [*sources, *generated]:
        delegation = source.rel in DELEGATION_MODULES
        for lit in source.live if id(source) in hand_written else ():
            text = lit.text.strip()
            where = f"{source.rel}:{lit.line}"
            if _GIT_PROGRAM_CONFIG.search(text):
                report.problems.append(
                    f"[{INDIRECT_SPAWN}] {where}: {text[:60]!r} is git configuration or an "
                    "option that runs another program"
                )
            if _SPAWN_NAME_LITERAL.match(text):
                report.problems.append(
                    f"[{INDIRECT_SPAWN}] {where}: a literal names the exec API {text!r}"
                )
            if _LINK_DIRECTIVE.search(text):
                report.problems.append(
                    f"[{INDIRECT_SPAWN}] {where}: a build-script link directive ({text[:60]!r})"
                )
        for m in _LINK_ATTR.finditer(source.code):
            report.problems.append(
                f"[{INDIRECT_SPAWN}] {source.rel}:{_line_of(source.code, m.start())}: "
                "#[link] / #[link_name] links native code the scan cannot read"
            )
        if delegation:
            continue
        consts = _consts(source)
        for m in _SET_ENV.finditer(source.code):
            where = f"{source.rel}:{_line_of(source.code, m.start())}"
            if m.group(1) == "envs":
                report.problems.append(
                    f"[{INDIRECT_SPAWN}] {where}: .envs(...) sets environment the scan cannot "
                    "read; set each variable with .env(KEY, ...)"
                )
                continue
            arg = _call_arg(source.code, m.end() - 1) or ""
            key_expr = arg.split(",")[0].strip()
            literal = re.fullmatch(rf'"{_MARK}(\d+){_MARK}"', key_expr)
            key = source.literals[int(literal.group(1))].text if literal else consts.get(key_expr)
            if key is None:
                report.problems.append(
                    f"[{INDIRECT_SPAWN}] {where}: environment variable name {key_expr!r} is not a "
                    "string literal (or a const of one) in this file, so it cannot be checked"
                )
            elif _PROGRAM_ENV.match(key):
                report.problems.append(
                    f"[{INDIRECT_SPAWN}] {where}: sets {key}, which makes an allowed program "
                    "run another one"
                )


def check_manifests(repo: Path, report: oc.Report) -> None:
    """A crate dependency that spawns processes or embeds an interpreter fails, under its own name
    or renamed (``snake = { package = "pyo3" }``), as does rustix with its ``runtime`` (exec)
    feature. No manifest is a check that cannot run (rule 4)."""
    manifests = sorted(repo.glob(CRATE_MANIFESTS))
    if not manifests:
        report.problems.append(f"[{CANNOT_RUN}] no crate manifest under {repo}/{CRATE_MANIFESTS}")
        return
    for manifest in manifests:
        rel = manifest.relative_to(repo).as_posix()
        try:
            data = tomllib.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
            report.problems.append(f"[{CANNOT_RUN}] {rel}: unreadable crate manifest: {exc}")
            continue
        tables = [data]
        targets = data.get("target")
        if isinstance(targets, dict):
            tables.extend(t for t in targets.values() if isinstance(t, dict))
        for table in tables:
            for section in ("dependencies", "build-dependencies"):
                deps = table.get(section)
                if not isinstance(deps, dict):
                    continue
                for raw_name, spec in deps.items():
                    name = raw_name.replace("_", "-")
                    package = spec.get("package", raw_name) if isinstance(spec, dict) else raw_name
                    package = str(package).replace("_", "-")
                    features = spec.get("features", []) if isinstance(spec, dict) else []
                    if {name, package} & _SPAWN_DEPENDENCIES:
                        report.problems.append(
                            f"[{SPAWN_TARGET}] {rel}: [{section}] {name} "
                            f"(package {package}) spawns processes or embeds an interpreter"
                        )
                    if package == "rustix" and "runtime" in features:
                        report.problems.append(
                            f"[{SPAWN_TARGET}] {rel}: [{section}] rustix with the runtime "
                            "feature (execve / execveat)"
                        )


def load_generated(out_dir: Path, report: oc.Report) -> list[Source]:
    """The build script's ``*.rs`` output (``$OUT_DIR``), which ``include!`` pulls into the shim
    and the source scan cannot otherwise see. Asked for and empty is a check that cannot run."""
    files = sorted(out_dir.glob("*.rs")) if out_dir.is_dir() else []
    if not files:
        report.problems.append(f"[{CANNOT_RUN}] no generated *.rs under {out_dir}")
        return []
    out: list[Source] = []
    for path in files:
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            report.problems.append(f"[{CANNOT_RUN}] $OUT_DIR/{path.name}: unreadable: {exc}")
            continue
        code, lits = lex_rust(text)
        code, _mods = strip_test_items(code)
        out.append(Source(f"$OUT_DIR/{path.name}", code, lits, text.splitlines()))
    return out


# --- the gate ----------------------------------------------------------------------------------


def check(
    repo: Path = REPO,
    *,
    corpus: Path | None = None,
    baseline: Path | None = None,
    owners: Path | None = None,
    allow_drop: frozenset[str] = frozenset(),
    allow_minor_mismatch: bool = False,
    generated: Path | None = None,
) -> oc.Report:
    """Run the four checks over ``repo`` and return one verdict. ``corpus`` / ``baseline`` /
    ``owners`` default to the paths under ``repo/tests/oracle``. ``generated`` is the build
    script's ``$OUT_DIR`` (``cargo test`` passes it), whose code gets the spawn checks too."""
    corpus = corpus or repo / "tests" / "oracle" / "corpus"
    baseline = baseline or repo / "tests" / "oracle" / "case-baseline.json"
    owners = owners or repo / "tests" / "oracle" / "native-owned.json"
    report = oc.Report()
    check_digests(corpus, report, allow_minor_mismatch=allow_minor_mismatch)
    check_baseline(corpus, baseline, report, allow_drop=allow_drop)
    check_baseline_history(repo, baseline, report)
    check_owned_have_cases(owners, corpus, report)
    sources = load_sources(repo, report)
    if sources:
        scan_literals(sources, recorded_units(corpus, report), report)
        built = load_generated(generated, report) if generated is not None else []
        check_spawns(sources, report, built)
    check_manifests(repo, report)
    return report


def check_owned_have_cases(owners: Path, corpus: Path, report: oc.Report) -> None:
    """A native-owned operation with no recorded case has nothing to be done against."""
    from harness import oracle_runner

    try:
        ownership = oracle_runner.load_ownership(owners)
    except OracleError as exc:
        report.problems.append(f"[{CANNOT_RUN}] {exc}")
        return
    current = corpus_cases(corpus)
    for op in ownership.native:
        if not current.get(op):
            report.problems.append(f"[{CANNOT_RUN}] {op} is native-owned and has no recorded cases")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    sub = parser.add_subparsers(dest="command", required=True)
    chk = sub.add_parser("check")
    chk.add_argument("--repo", type=Path, default=REPO)
    chk.add_argument("--allow-case-drop", action="append", default=[], metavar="OP/CASE")
    chk.add_argument("--allow-python-minor-mismatch", action="store_true")
    chk.add_argument("--generated", type=Path, default=None, metavar="OUT_DIR")
    bl = sub.add_parser("baseline")
    bl.add_argument("--repo", type=Path, default=REPO)
    bl.add_argument("--allow-shrink", action="store_true")
    bl.add_argument("--reason", default="", help="why the lost cases leave (required to shrink)")
    args = parser.parse_args(list(sys.argv[1:] if argv is None else argv))
    if args.command == "check":
        report = check(
            args.repo,
            allow_drop=frozenset(args.allow_case_drop),
            allow_minor_mismatch=args.allow_python_minor_mismatch,
            generated=args.generated,
        )
    else:
        report = write_baseline(
            args.repo / "tests" / "oracle" / "corpus",
            args.repo / "tests" / "oracle" / "case-baseline.json",
            allow_shrink=args.allow_shrink,
            reason=args.reason,
        )
    print(report.summary())
    return 0 if report.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
