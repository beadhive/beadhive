"""Help content against the operation catalog (bh-tprdxv).

Rust ADR Decision 4 and Decision 9 rule 1, as amended by A8 (operator answer 3): ``--help`` and
usage are not byte-exact and not in the replay corpus. A check compares their CONTENT (commands,
arguments and flags) with the catalog instead. This is that check, run on the help Typer renders
today; the shim may serve help from the generated tree only once it passes.

For every command path the catalog projects (aliases included), every ``cli_parents`` group and
the root, the rendered page must show:

- its usage line naming the path;
- every catalog parameter of the command, as a flag (each of its spellings) or as an argument
  token, and the catalog's own spelling (``policy.naming.parameters``) where it declares one;
- for a group, every child the catalog lists as not hidden;
- nothing else, except what a named flag accounts for.

Catalog format 1 neither says whether a parameter is an option or an argument nor spells flags
outside the policy, so those spellings come from the Typer parameter of the same name. That, and
every rendered item the catalog does not describe, is a named flag on the verdict's first line
(Decision 9 rule 3). A page that cannot be read fails (rule 4).

The module also holds the currency check for ``crates/beadhive/tests/fixtures/typer-tree.json``,
the Typer side of the Rust tree diff (``crates/beadhive/tests/tree_diff.rs``).
"""

from __future__ import annotations

import contextlib
import dataclasses
import functools
import io
import json
import re
import subprocess
import sys
from collections import Counter
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
import typer.rich_utils
from typer.main import get_command

from beadhive.adapters.cli.declarations import TRANSPORT_MECHANICS
from beadhive.cli import app

pytestmark = pytest.mark.reads_repo(
    paths=["docs/schemas/wire/index.json", "docs/schemas/wire/v*/operation-catalog-v1.json"]
)

ROOT = Path(__file__).resolve().parents[1]
_WIRE = ROOT / "docs" / "schemas" / "wire"

#: Every flag a verdict may carry today, and what it accounts for. A new one is a new tolerance; it
#: changes this table in the same review.
FLAGS: Mapping[str, str] = {
    "click-help-option": "`--help` rows, Click's own option, which the catalog does not declare",
    "conventional-short-absent": "options without the short flag policy.naming.parameters names",
    "plugin-manifest": "group rows for commands mounted from plugin manifests, not the catalog",
    "root-callback": "root option rows of the callback the catalog's exclusions name",
    "transport-mechanics": "group-callback option rows of declared transport mechanics",
    "typer-spelling": (
        "argument tokens and flag spellings taken from Typer, because catalog format 1 neither "
        "says a parameter is positional nor spells flags outside policy.naming.parameters"
    ),
}
EXPECTED_FLAGS = frozenset(FLAGS)

_ANSI = re.compile(r"\x1b\[[0-9;]*m")


def _catalog() -> dict[str, Any]:
    index = json.loads((_WIRE / "index.json").read_text(encoding="utf-8"))
    latest = index["latest"]
    return json.loads(
        (_WIRE / f"v{latest}" / "operation-catalog-v1.json").read_text(encoding="utf-8")
    )


@dataclass(frozen=True)
class Projection:
    """One catalog CLI path: its parameters (CLI name -> operation parameter) and hidden state."""

    path: str
    parameters: tuple[tuple[str, str], ...]
    declared_hidden: bool


@dataclass(frozen=True)
class Catalog:
    """What the help check reads from the catalog."""

    commands: Mapping[str, Projection]
    groups: Mapping[str, bool]  # path -> declared_hidden
    spellings: Mapping[str, Mapping[str, Any]]  # operation parameter -> policy entry
    excludes_root_callback: bool


def catalog_view(document: Mapping[str, Any]) -> Catalog:
    commands: dict[str, Projection] = {}
    for operation in document["operations"]:
        cli = operation["surfaces"].get("cli")
        if cli is None:
            continue
        for projection in (cli, *cli["aliases"]):
            mapping = projection["parameter_map"]
            commands[projection["path"]] = Projection(
                path=projection["path"],
                parameters=tuple(
                    (name, mapping.get(name, name)) for name in projection["parameters"]
                ),
                declared_hidden=bool(projection["declared_hidden"]),
            )
    return Catalog(
        commands=commands,
        groups={row["path"]: bool(row["declared_hidden"]) for row in document["cli_parents"]},
        spellings={
            entry["name"]: entry for entry in document["policy"]["naming"]["parameters"].values()
        },
        excludes_root_callback=any(
            row["name"] == "root callback" and row["surface"] == "cli"
            for row in document["exclusions"]
        ),
    )


# --- rendering and reading a page ----------------------------------------------------------------


@contextlib.contextmanager
def _wide_console() -> Iterator[None]:
    """Render at a fixed, wide width so no flag column is folded."""

    saved = typer.rich_utils.MAX_WIDTH
    typer.rich_utils.MAX_WIDTH = 160
    try:
        yield
    finally:
        typer.rich_utils.MAX_WIDTH = saved


def _context(words: list[str]) -> tuple[Any, Any]:
    """The command at ``words`` and its context, built without running any callback. Typer's
    command classes are used through their own interface (``context_class``, ``get_command``),
    not by ``isinstance`` against an imported click."""

    command = _root()
    context = command.context_class(command, info_name="bh", resilient_parsing=True)
    for word in words:
        child = _group(command) and command.get_command(context, word)
        assert child, f"Typer has no `{' '.join(words)}`"
        command = child
        context = command.context_class(
            command, info_name=word, parent=context, resilient_parsing=True
        )
    return command, context


@functools.cache
def _root() -> Any:
    """Typer's Click tree, built once: building it costs about as much as a hundred pages."""

    return get_command(app)


def _group(command: Any) -> bool:
    return getattr(command, "commands", None) is not None


def render(path: str) -> str:
    """The help page Typer prints for ``bh <path> --help``."""

    command, context = _context(path.split())
    out = io.StringIO()
    with _wide_console(), contextlib.redirect_stdout(out):
        returned = command.get_help(context)
    return _ANSI.sub("", out.getvalue() + (returned or ""))


@dataclass(frozen=True)
class Row:
    """One table row of a page: the parts of its leading cell (``--dry-run,--preview`` is two)
    and every token of its first line, for the spellings in later columns (short, ``--no-x``)."""

    parts: tuple[str, ...]
    tokens: frozenset[str]

    @property
    def flag(self) -> bool:
        return self.parts[0].startswith("-")


@dataclass
class Page:
    """What a help page shows: the usage line's command words and its table rows."""

    usage: list[str]
    rows: list[Row] = field(default_factory=list)


def normalize(token: str) -> str:
    """An argument token as a renderer may show it (``[<id>]``, ``[HIVE]...``), compared."""

    return token.removesuffix("...").strip("[]").lower()


def _split(token: str) -> list[str]:
    return [part for part in token.split(",") if part]


def _panel_rows(cells: list[str]) -> Iterator[Row]:
    """The rows of one panel. A row starts at the panel's name column (after Typer's ``*``
    required marker, when it has one); a wrapped help line starts further in."""

    starts = []
    for cell in cells:
        tokens = cell.split()
        if not tokens:
            continue
        if tokens[0] == "*":
            starts.append(cell.index(tokens[1], cell.index("*") + 1) if len(tokens) > 1 else 0)
        else:
            starts.append(len(cell) - len(cell.lstrip()))
    if not starts:
        return
    name_column = min(starts)
    for cell in cells:
        tokens = cell.split()
        if not tokens:
            continue
        if tokens[0] == "*":
            tokens = tokens[1:]
        elif len(cell) - len(cell.lstrip()) != name_column:
            continue
        if tokens:
            parts = tuple(_split(tokens[0]))
            yield Row(
                parts=parts if parts[0].startswith("-") else (normalize(parts[0]),),
                tokens=frozenset(part for token in tokens for part in _split(token)),
            )


def read(text: str) -> Page:
    """Reads a rendered page: the command words of its usage line and its panels' rows."""

    lines = text.splitlines()
    usage = next((line.split() for line in lines if "Usage:" in line), [])
    words = usage[usage.index("Usage:") + 1 :] if usage else []
    page = Page(usage=[w for w in words if re.fullmatch(r"[a-z][a-z0-9-]*", w)])
    cells: list[str] | None = None
    for line in (line.strip() for line in lines):
        if line.startswith("╭"):
            cells = []
        elif line.startswith("╰") and cells is not None:
            page.rows.extend(_panel_rows(cells))
            cells = None
        elif cells is not None and line.startswith("│") and line.endswith("│"):
            cells.append(line[1:-1])
    return page


# --- what the catalog says a page shows ----------------------------------------------------------


@dataclass(frozen=True)
class Option:
    """An option the page must show: every spelling in one row."""

    name: str
    spellings: tuple[str, ...]
    why: dict[str, str]  # spelling -> whose spelling (the catalog's or Typer's)


@dataclass
class Expected:
    """A page's expected content: ``options`` and ``words`` (commands, argument tokens) must be
    shown; an ``allowed`` row may be, under the named flag that accounts for it."""

    path: str
    options: list[Option] = field(default_factory=list)
    words: dict[str, str] = field(default_factory=dict)  # token -> what it is
    allowed: dict[str, str] = field(default_factory=dict)  # row part -> flag name
    hidden: dict[str, str] = field(
        default_factory=dict
    )  # child word -> what, hidden by the catalog
    failures: list[str] = field(default_factory=list)
    flags: Counter[str] = field(default_factory=Counter)


def _parameters_expected(
    expected: Expected,
    projection: Projection,
    command: Any,
    context: Any,
    catalog: Catalog,
) -> None:
    by_name = {param.name: param for param in command.params}
    for name, operation_parameter in projection.parameters:
        param = by_name.get(name)
        if param is None:
            expected.failures.append(
                f"`{projection.path}`: catalog parameter `{name}` has no Typer parameter to render"
            )
            continue
        if getattr(param, "hidden", False):
            expected.failures.append(
                f"`{projection.path}`: `{name}` is hidden in Typer; catalog format 1 cannot say so"
            )
            continue
        if param.param_type_name == "argument":
            expected.words[normalize(param.make_metavar(context))] = f"argument `{name}`"
            expected.flags["typer-spelling"] += 1
            continue
        spellings = (*param.opts, *param.secondary_opts)
        why = {spelling: "Typer's spelling" for spelling in spellings}
        policy = catalog.spellings.get(operation_parameter)
        if policy is not None:
            shorts = [s for s in spellings if not s.startswith("--")]
            short = policy.get("short", ...)
            if short is None and shorts:
                expected.failures.append(
                    f"`{projection.path}`: `{name}` has short flag {shorts}; the catalog says "
                    f"`{policy['flag']}` has none"
                )
            elif isinstance(short, str) and short not in spellings:
                expected.flags["conventional-short-absent"] += 1
            declared = [policy["flag"], *([short] if isinstance(short, str) else [])]
            for spelling in declared:
                if spelling in spellings:
                    why[spelling] = "the catalog's spelling"
            if policy["flag"] not in spellings:
                expected.failures.append(
                    f"`{projection.path}`: `{name}` is not spelled `{policy['flag']}` as the "
                    f"catalog declares (Typer: {list(spellings)})"
                )
        expected.flags["typer-spelling"] += sum(1 for w in why.values() if w == "Typer's spelling")
        expected.options.append(Option(name=name, spellings=spellings, why=why))


def _children(path: str, catalog: Catalog) -> tuple[dict[str, str], dict[str, str]]:
    """The children of the group at ``path``, as ``word -> what``: those the catalog shows and
    those it hides."""

    prefix = f"{path} " if path else ""
    shown: dict[str, str] = {}
    hidden: dict[str, str] = {}
    for kind, rows in (
        ("command", {p: c.declared_hidden for p, c in catalog.commands.items()}),
        ("group", catalog.groups),
    ):
        for child, is_hidden in rows.items():
            rest = child.removeprefix(prefix)
            if child.startswith(prefix) and rest and " " not in rest:
                (hidden if is_hidden else shown)[rest] = f"{kind} `{child}`"
    return shown, hidden


def expected_content(path: str, catalog: Catalog) -> Expected:
    """What the page of ``bh <path> --help`` must show, from the catalog."""

    command, context = _context(path.split() if path else [])
    expected = Expected(path=path)
    expected.allowed["--help"] = "click-help-option"
    projection = catalog.commands.get(path)
    if projection is not None:
        _parameters_expected(expected, projection, command, context, catalog)
    if _group(command):
        shown, hidden = _children(path, catalog)
        expected.words.update(shown)
        expected.hidden.update(hidden)
        for child in command.list_commands(context):
            full = f"{path} {child}".strip()
            if full in app._bh_manifest_commands or full in app._bh_manifest_parents:
                expected.allowed[child] = "plugin-manifest"
    if projection is None and command.params:
        if not path:
            name = "root-callback" if catalog.excludes_root_callback else None
        else:
            mechanics = {mechanic.path for mechanic in TRANSPORT_MECHANICS}
            name = "transport-mechanics" if path in mechanics else None
        for param in command.params:
            spellings = (
                [*param.opts, *param.secondary_opts] if param.param_type_name == "option" else []
            )
            if name is None:
                expected.failures.append(
                    f"`{path or '<root>'}`: parameter `{param.name}` is in Typer only"
                )
                continue
            for spelling in spellings:
                expected.allowed[spelling] = name
            if param.param_type_name == "argument":
                expected.allowed[normalize(param.make_metavar(context))] = name
    return expected


@dataclass
class Verdict:
    pages: int = 0
    flags: Counter[str] = field(default_factory=Counter)
    failures: list[str] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return not self.failures

    def __str__(self) -> str:
        outcome = "PASS" if self.passed else f"FAIL ({len(self.failures)} differences)"
        flags = ", ".join(
            f"{name}[{count}: {FLAGS.get(name, 'unknown flag')}]"
            for name, count in sorted(self.flags.items())
        )
        lines = [f"help content against the catalog: {outcome}; flags: {flags or 'none'}"]
        lines.append(f"compared: {self.pages} help pages")
        lines.extend(f"- {failure}" for failure in self.failures)
        return "\n".join(lines)


def check_page(expected: Expected, text: str, verdict: Verdict) -> None:
    """Compares one rendered page with what the catalog says it shows."""

    label = expected.path or "<root>"
    verdict.pages += 1
    verdict.failures.extend(expected.failures)
    verdict.flags.update(expected.flags)
    page = read(text)
    fail = verdict.failures.append
    if not page.usage:
        fail(f"`{label}`: cannot read the help page (no usage line)")
        return
    if page.usage[: 1 + len(expected.path.split())] != ["bh", *expected.path.split()]:
        fail(f"`{label}`: usage `{' '.join(page.usage)}` does not name the path")
    shown = Counter(row.parts for row in page.rows)
    for parts, count in shown.items():
        if count > 1:
            fail(f"`{label}`: row `{','.join(parts)}` is shown {count} times")
    unclaimed = list(page.rows)
    for option in expected.options:
        rows = [row for row in page.rows if set(row.parts) & set(option.spellings)]
        tokens = frozenset().union(*(row.tokens for row in rows))
        for spelling in option.spellings:
            if spelling not in tokens:
                fail(
                    f"`{label}`: flag `{spelling}` (`{option.name}`, {option.why[spelling]}) "
                    "is not on the page"
                )
        unclaimed = [row for row in unclaimed if row not in rows]
    for token, what in expected.words.items():
        rows = [row for row in page.rows if not row.flag and row.parts == (token,)]
        if not rows:
            fail(f"`{label}`: `{token}` ({what}) is not on the page")
        unclaimed = [row for row in unclaimed if row not in rows]
    for row in unclaimed:
        if not row.flag and row.parts[0] in expected.hidden:
            fail(f"`{label}`: {expected.hidden[row.parts[0]]} is shown; the catalog hides it")
            continue
        names = {expected.allowed.get(part) for part in row.parts}
        if None in names:
            kind = "flag" if row.flag else "row"
            fail(f"`{label}`: {kind} `{','.join(row.parts)}` is not in the catalog")
        else:
            verdict.flags.update(name for name in names if name)


def check(paths: list[str], catalog: Catalog, pages: Mapping[str, str] | None = None) -> Verdict:
    """The verdict for ``paths``; ``pages`` replaces a rendered page (for planted differences)."""

    verdict = Verdict()
    if not paths:
        verdict.failures.append("no help pages to check")
    for path in paths:
        text = render(path) if pages is None or path not in pages else pages[path]
        check_page(expected_content(path, catalog), text, verdict)
    return verdict


def every_page(catalog: Catalog) -> list[str]:
    """The root, every catalog group and every catalog command path."""

    return ["", *sorted(catalog.groups), *sorted(catalog.commands)]


# --- tests ---------------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def catalog() -> Catalog:
    return catalog_view(_catalog())


def test_every_help_page_shows_the_catalogs_commands_arguments_and_flags(catalog) -> None:
    pages = every_page(catalog)
    verdict = check(pages, catalog)
    print(verdict)
    assert verdict.passed, str(verdict)
    assert verdict.pages == len(pages) == 1 + len(catalog.groups) + len(catalog.commands)
    assert len(catalog.commands) > 300, "the catalog projects too few commands to be the release"
    first = str(verdict).splitlines()[0]
    assert set(verdict.flags) == EXPECTED_FLAGS, first
    for name in EXPECTED_FLAGS:
        assert name in first


def _planted(catalog: Catalog, path: str, edit) -> Verdict:
    verdict = check([path], catalog, {path: edit(render(path))})
    assert not verdict.passed, f"the planted difference passed:\n{verdict}"
    return verdict


def _drop_rows(text: str, token: str) -> str:
    return "\n".join(
        line
        for line in text.splitlines()
        if not re.search(rf"│\s+\*?\s*{re.escape(token)}(?=[\s,])", line)
    )


def test_a_planted_missing_flag_fails(catalog) -> None:
    assert check(["work claim"], catalog).passed
    verdict = _planted(catalog, "work claim", lambda text: _drop_rows(text, "--json"))
    assert any("`--json`" in f and "not on the page" in f for f in verdict.failures), verdict
    # A flag the catalog does not spell, so its spelling is Typer's.
    verdict = _planted(catalog, "work claim", lambda text: _drop_rows(text, "--collapse"))
    assert any("`--collapse`" in f for f in verdict.failures), verdict
    # A secondary spelling.
    verdict = _planted(catalog, "hive init", lambda text: text.replace("--no-furnish", "     "))
    assert any("`--no-furnish`" in f for f in verdict.failures), verdict


def test_a_planted_extra_flag_or_argument_fails(catalog) -> None:
    def add_row(text: str, before: str, row: str) -> str:
        assert before in text
        return text.replace(before, f"{row}\n{before}", 1)

    verdict = _planted(
        catalog, "work claim", lambda text: add_row(text, "│ --json", "│ --frobnicate  TEXT  x │")
    )
    assert any("`--frobnicate` is not in the catalog" in f for f in verdict.failures), verdict
    verdict = _planted(
        catalog, "work claim", lambda text: add_row(text, "│   [<id>]", "│   EXTRA  TEXT  x │")
    )
    assert any("`extra` is not in the catalog" in f for f in verdict.failures), verdict
    # The same flag twice.
    verdict = _planted(
        catalog, "work claim", lambda text: add_row(text, "│ --json", "│ --json  again │")
    )
    assert any("`--json` is shown 2 times" in f for f in verdict.failures), verdict


def test_a_planted_missing_argument_or_command_fails(catalog) -> None:
    verdict = _planted(catalog, "work claim", lambda text: _drop_rows(text, "[<id>]"))
    assert any("argument `bead`" in f for f in verdict.failures), verdict
    verdict = _planted(catalog, "work", lambda text: _drop_rows(text, "claim"))
    assert any("command `work claim`" in f for f in verdict.failures), verdict
    verdict = _planted(catalog, "", lambda text: _drop_rows(text, "work"))
    assert any("group `work`" in f for f in verdict.failures), verdict
    verdict = _planted(
        catalog, "", lambda text: text.replace("│ hive ", "│ wt  hidden alias group │\n│ hive ", 1)
    )
    assert any("group `wt` is shown; the catalog hides it" in f for f in verdict.failures), verdict
    verdict = _planted(
        catalog, "work claim", lambda text: text.replace("bh work claim", "bh claim")
    )
    assert any("does not name the path" in f for f in verdict.failures), verdict


def test_a_catalog_parameter_typer_does_not_render_fails(catalog) -> None:
    projection = catalog.commands["work claim"]
    planted = Catalog(
        commands={
            **catalog.commands,
            "work claim": Projection(
                path="work claim",
                parameters=(*projection.parameters, ("phantom", "phantom")),
                declared_hidden=False,
            ),
        },
        groups=catalog.groups,
        spellings=catalog.spellings,
        excludes_root_callback=catalog.excludes_root_callback,
    )
    verdict = check(["work claim"], planted)
    assert any("`phantom` has no Typer parameter" in f for f in verdict.failures), verdict
    # The catalog spells a flag Typer does not.
    respelled = dict(catalog.spellings)
    respelled["as_json"] = {**respelled["as_json"], "flag": "--as-json"}
    planted = dataclasses.replace(catalog, spellings=respelled)
    verdict = check(["work claim"], planted)
    assert any("not spelled `--as-json`" in f for f in verdict.failures), verdict


def test_a_page_that_cannot_be_read_fails(catalog) -> None:
    for text in ("", "no usage line\n╭─ Options ─╮\n│ --json  x │\n╰───╯\n"):
        verdict = check(["work claim"], catalog, {"work claim": text})
        assert any("cannot read the help page" in f for f in verdict.failures), verdict
    # A usage line and no table: every catalog parameter is missing.
    verdict = check(["work claim"], catalog, {"work claim": "Usage: bh work claim [OPTIONS]\n"})
    assert sum("is not on the page" in f for f in verdict.failures) == 7, verdict
    assert not check([], catalog).passed


@pytest.mark.reads_repo(paths=["**"])
def test_the_typer_tree_dump_is_current() -> None:
    """The Rust tree diff's Typer side is the live tree. The script composes the tree with no
    host config, in its own process."""

    script = ROOT / "scripts" / "render_typer_tree.py"
    result = subprocess.run(
        [sys.executable, str(script), "--check"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
