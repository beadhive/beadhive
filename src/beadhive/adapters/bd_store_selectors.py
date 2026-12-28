"""Which `bd` arguments, settings and environment variables choose the store a call acts on
(bh-mmmplz).

A command that runs ``bd -C <store>`` and then forwards the caller's arguments is only scoped
to ``<store>`` if nothing selects another one. bd (1.4.0) lets a later ``-C``, ``--directory``,
``--db``, ``--database`` or ``--global``, the ``BD_DB`` / ``BEADS_DB`` variables, the server
database variable and ``routing.*`` all win over the first ``-C``.

Pure: arguments and parsed command words in, a verdict out. It reads nothing and
imports nothing from the rest of bh, so every passthrough can share it (``bh hq bd`` today).

It errs toward refusing: a spelling it cannot place is treated as one that may select a store.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence

#: Fixed values for the child that keep every bead in the store it runs on. bd reads
#: ``routing.*`` from several files; these outrank all of them.
ROUTING_ENV = {
    "BD_ROUTING_MODE": "",
    "BD_ROUTING_DEFAULT": ".",
    "BD_ROUTING_MAINTAINER": ".",
    "BD_ROUTING_CONTRIBUTOR": ".",
}

#: Environment variables that pick the database or its files, so they are removed from the
#: child's environment. The server ADDRESS and MODE variables
#: (``BEADS_DOLT_SERVER_HOST`` / ``_PORT`` / ``_SOCKET`` / ``_USER`` / ``_TLS`` / ``_MODE``,
#: ``BEADS_DOLT_PORT``, ``BD_DOLT_HOST``, ``BEADS_DOLT_SHARED_SERVER``,
#: ``BEADS_SHARED_SERVER_DIR``) stay: a host may reach its own store's server through them, and
#: none changes which database name bd opens there.
STORE_ENV = frozenset(
    {"BD_DB", "BD_DATABASE", "BD_GLOBAL", "BEADS_DB", "BEADS_DIR"}
    | {"BEADS_DOLT_SERVER_DATABASE", "BEADS_DOLT_DATA_DIR"}
)

# A long flag with one of these words in its name selects, or may select, a store.
_STORE_WORDS = frozenset({"db", "database", "directory", "global", "repo", "server"})
# bd flags that carry one of those words and select no store.
_NOT_SELECTORS = frozenset({"--source-db", "--update-repo-id", "--server"})
# Short flags that take a value in every bd command defining them: the rest of a bundle is
# that value. Any other letter may be a switch, so a later ``C`` in the bundle still counts.
_VALUE_SHORTS = frozenset("bdlmost")
#: Commands that can re-point a store. When the command cannot be parsed, naming one refuses.
_REPOINTING = ("connect", "init", "dolt", "repo", "config", "doctor", "sql")
_GH_REPO = re.compile(r"(?:[\w-]+\.[\w.-]+/)?[A-Za-z0-9][\w-]*/\w[\w.-]*")

# Read left to right, so a quote inside one of these stays inside it. A backslash is taken only
# where it cannot escape a quote. Comments are not read: what opens one outside quotes refuses.
_SQL_QUOTED = re.compile(
    r"""(?P<string>'(?:[^'\\]|''|\\[^'"])*'|"(?:[^"\\]|""|\\[^'"])*")"""
    r"""|(?P<name>`(?:[^`]|``)*`)"""
)
_SQL_NUMBER = re.compile(r"(?<![\w$.])\d+\.\d+(?![\w$.])")
_SQL_WRITES = re.compile(
    r"\b(insert|update|delete|replace|drop|alter|create|truncate|rename|call)\b"
)


def store_selection(args: Iterable[object], words: Sequence[str] | None) -> str:
    """What in `args` would point bd at another store, or ``""``.

    `words` are the command and its positionals with bd's global flags removed, or ``None``
    when bd's command could not be parsed."""
    tokens = [str(a) for a in args]
    for index, token in enumerate(tokens):
        # A ``--`` after a flag may be that flag's value, so only another one ends the options.
        if token == "--" and not (index and tokens[index - 1].startswith("-")):
            break
        if token.startswith("--"):
            name = token.split("=", 1)[0]
            if name == "--repo" and _is_github_gate(tokens, index, words):
                continue
            if name not in _NOT_SELECTORS and _STORE_WORDS & set(name[2:].split("-")):
                return name
        elif token.startswith("-"):
            for letter in token[1:]:
                if letter == "C":
                    return token
                if letter in _VALUE_SHORTS or letter == "=":
                    break
    if words is None:
        return next((command for command in _REPOINTING if command in tokens), "")
    return _command_selection(list(words), tokens)


def _is_github_gate(tokens: list[str], index: int, words: Sequence[str] | None) -> bool:
    """``gate create --type gh:pr --repo owner/repo``: there ``--repo`` names a GitHub
    repository to watch."""
    _, equals, value = tokens[index].partition("=")
    if not equals:
        value = tokens[index + 1] if index + 1 < len(tokens) else ""
    return (
        list(words or [])[:2] == ["gate", "create"]
        and any(t.rsplit("=", 1)[-1] in ("gh:pr", "gh:run") for t in tokens)
        and bool(_GH_REPO.fullmatch(value))
    )


def _command_selection(words: list[str], tokens: list[str]) -> str:
    """The commands that reach another store without a flag. A subcommand is looked for in
    the raw `tokens`: bd's flag parsing can run one that `words` took for a flag's value."""
    verb, rest = (words[0], words[1:]) if words else ("", [])
    if verb in ("connect", "init"):
        return verb
    if verb == "dolt" and "set" in tokens:
        return "dolt set"
    if verb == "repo" and "add" in tokens:
        return "repo add"
    if verb == "config" and _repoints_config(rest, tokens):
        return "config set"
    if verb == "doctor" and _doctor_path(rest, tokens):
        return "doctor <path>"
    if verb == "sql" and not all(map(_sql_stays, sql_statements(words, tokens))):
        return "sql"
    return ""


def _repoints_config(words: list[str], tokens: list[str]) -> bool:
    """Whether ``config <words>`` changes where the store is. Unsetting ``routing.*`` only
    brings creates home, so it is allowed."""
    keys = [word.split("=", 1)[0] for word in words]
    dolt = any(k.startswith("dolt.") and not k.startswith("dolt.auto-") for k in keys)
    routed = any(k.split(".")[0] in ("routing", "repos") for k in keys)
    if {"set", "set-many"} & set(tokens):
        return dolt or routed
    return dolt and "unset" in words


# The flags of ``doctor``, and bd's global ones, that take the next token as their value.
_DOCTOR_VALUES = frozenset(
    {"--check", "--migration", "--orchestrator-duplicates-threshold", "--output"}
    | {"--actor", "--dolt-auto-commit", "--mem-profile"}
)


def _doctor_path(rest: list[str], tokens: list[str]) -> bool:
    """Whether ``doctor`` names a workspace: a positional that is no flag's value."""
    rest = list(rest)
    remaining = iter(tokens)
    for token in remaining:
        # ``-o``, also last in a bundle such as ``-vo``: after its first ``o`` nothing is left.
        short = re.fullmatch(r"-[^-o=]*o", token)
        if short or token in _DOCTOR_VALUES:
            value = next(remaining, None)
            if value in rest:
                rest.remove(value)
    return bool(rest)


def sql_statements(words: Sequence[str], tokens: Sequence[str]) -> list[str]:
    """The statements of ``sql``: its positionals, plus what after ``--`` starts with a dash,
    which `words` leave out."""
    tail = tokens[tokens.index("--") + 1 :] if "--" in tokens else []
    return [*words[1:], *(token for token in tail if token.startswith("-"))]


def _sql_text(statement: str) -> str | None:
    """`statement` lower-cased with strings emptied and backticked names made plain, or ``None``
    when it is not one simple statement: a comment, a stray quote or a second statement."""
    plain = {"string": "''", "name": " x "}
    body = statement.strip().removesuffix(";")
    text = _SQL_QUOTED.sub(lambda found: plain[found.lastgroup], body).strip().lower()
    if re.search(r"--|#|//|/\*|;|\\|['\"`]", text.replace("''", "")):
        return None
    return text


def sql_reads(statement: str) -> bool:
    """Whether `statement` is one simple statement that can only read."""
    text = _sql_text(statement)
    if text is None:
        return False
    verb = re.match(r"\(*\s*([a-z_]*)", text).group(1)
    if verb == "show":
        return True
    if verb in ("select", "describe", "desc"):
        return not re.search(r"\binto\b", text)
    return verb in ("explain", "with") and not _SQL_WRITES.search(text)


def _sql_stays(statement: str) -> bool:
    """Whether `statement` only reads, or writes unqualified tables of the current database.

    A read may name any database. A write must be one ``INSERT`` / ``UPDATE`` / ``DELETE`` /
    ``REPLACE`` (or ``CALL DOLT_ADD`` / ``DOLT_COMMIT``) with no dot outside a number or a
    string: ``other.issues`` is another store on a shared server."""
    text = _sql_text(statement)
    if text is None:
        return False
    if not text or sql_reads(statement):
        return True
    if re.match(r"call\s+dolt_(add|commit)\s*\(", text):
        return True
    dml = re.match(r"(insert|update|delete|replace)\b", text)
    return bool(dml) and "." not in _SQL_NUMBER.sub("0", text)
