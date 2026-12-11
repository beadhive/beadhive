"""The one supported-Dolt-server-version check behind every HQ SQL identity fence (bh-bwo53).

``beadhive.dolt_server_version`` replaced sixteen ``version != "2.3.5"`` literals in
``hq_sql_config``, ``hq_sql_operator``, ``hq_sql_receiver`` and ``hq_sql_runtime``; bh-arwla
added the release catalog store and made each refusal name the version seen. These tests pin
four things: the accepted set is exactly 2.3.5 and 2.7.7 (bh-e11pm added 2.7.7), the check is
fail-closed at its boundaries, every call site keeps its exception type and fixed message (a
principal, database or branch mismatch exactly as before, a version refusal with the bounded
version and the allowed set appended), and no first-party module reads ``DOLT_VERSION()``
without passing it straight to the named check.
"""

from __future__ import annotations

import ast
import math
import re
import warnings
from pathlib import Path

import pytest

from beadhive import dolt_server_version as dsv
from beadhive.dolt_server_version import (
    SUPPORTED_DOLT_SERVER_VERSIONS,
    UnsupportedDoltVersion,
    allowed_dolt_versions,
    describe_dolt_version,
    is_supported_dolt_version,
    refuse_unsupported_dolt_version,
    require_supported_dolt_version,
)

pytestmark = pytest.mark.reads_repo(paths=["packages/**", "src/beadhive/**"])

SRC = Path(__file__).resolve().parents[1] / "src" / "beadhive"


class _Str(str):
    """A ``str`` subclass: no SQL driver returns one, so the check refuses it."""


# --- the accepted set and its boundaries ------------------------------------------------------


def test_the_accepted_set_is_exactly_2_3_5_and_2_7_7():
    # bh-e11pm: 2.7.7 (the pin) after the write-guard, semantics and qualification work
    # (bh-rvznw, bh-9adc1, bh-6q7g3); 2.3.5 kept as best effort, because every HQ server and
    # hq-service are on it until they move. Widening this is a deliberate edit, never a side
    # effect.
    assert frozenset({"2.3.5", "2.7.7"}) == SUPPORTED_DOLT_SERVER_VERSIONS
    assert isinstance(SUPPORTED_DOLT_SERVER_VERSIONS, frozenset)
    assert allowed_dolt_versions() == "2.3.5, 2.7.7"


@pytest.mark.parametrize("version", ["2.3.5", "2.7.7"])
def test_the_supported_versions_are_accepted(version):
    assert is_supported_dolt_version(version) is True
    assert require_supported_dolt_version(version) == version


@pytest.mark.parametrize(
    "version",
    [
        # neighbours and the measured newer stable lines
        "2.3.4",
        "2.3.6",
        "2.3.50",
        "2.2.0",
        "2.4.0",
        "2.4.2",
        "2.6.2",
        "2.7.0",
        "2.7.6",
        "2.7.8",
        "2.7.70",
        "2.8.0",
        "3.0.0",
        "1.3.5",
        # pre-release and build suffixes
        "2.3.5-rc1",
        "2.3.5-alpha",
        "2.3.5-",
        "2.3.5+build.7",
        "2.3.5-SNAPSHOT",
        "2.7.7-rc1",
        "2.7.7+build.7",
        # malformed and padded forms
        "v2.3.5",
        "v2.7.7",
        "2.7.7.0",
        " 2.7.7",
        "2.7.7\n",
        "2.3",
        "2.3.5.0",
        "02.3.5",
        "2.3.05",
        " 2.3.5",
        "2.3.5 ",
        "2.3.5\n",
        "2.3.5\x00",
        "2,3,5",
        "2.3.5; DROP TABLE x",
        # empty
        "",
    ],
)
def test_every_other_string_is_refused(version):
    assert is_supported_dolt_version(version) is False
    with pytest.raises(UnsupportedDoltVersion):
        require_supported_dolt_version(version)


@pytest.mark.parametrize(
    "version",
    [
        None,
        235,
        2.35,
        b"2.3.5",
        bytearray(b"2.3.5"),
        ("2.3.5",),
        ["2.3.5"],
        {"2.3.5"},
        _Str("2.3.5"),
    ],
    ids=["none", "int", "float", "bytes", "bytearray", "tuple", "list", "set", "str-subclass"],
)
def test_non_string_values_are_refused(version):
    assert is_supported_dolt_version(version) is False
    with pytest.raises(UnsupportedDoltVersion):
        require_supported_dolt_version(version)


def test_an_unhashable_value_is_refused_not_raised():
    # Fail-closed: the type gate runs before set membership, so nothing escapes as TypeError.
    assert is_supported_dolt_version({"version": "2.3.5"}) is False


def test_extending_the_set_admits_exactly_the_added_version(monkeypatch):
    monkeypatch.setattr(
        dsv, "SUPPORTED_DOLT_SERVER_VERSIONS", frozenset({"2.3.5", "2.7.7", "2.7.8"})
    )
    assert is_supported_dolt_version("2.7.8")
    assert is_supported_dolt_version("2.7.7")
    assert not is_supported_dolt_version("2.7.9")
    assert not is_supported_dolt_version("2.7.8-rc1")
    assert allowed_dolt_versions() == "2.3.5, 2.7.7, 2.7.8"


# --- the error names what was seen and what is allowed, boundedly ----------------------------


def test_the_refusal_names_the_version_seen_and_the_versions_allowed():
    with pytest.raises(UnsupportedDoltVersion) as refused:
        require_supported_dolt_version("2.7.8")
    assert str(refused.value) == (
        "Dolt server version '2.7.8' is not supported; supported: 2.3.5, 2.7.7"
    )
    assert isinstance(refused.value, ValueError)


def test_the_refusal_quotes_a_suffixed_version():
    assert describe_dolt_version("2.3.5-rc1") == "'2.3.5-rc1'"
    assert describe_dolt_version("2.3.5+build.7") == "'2.3.5+build.7'"


@pytest.mark.parametrize(
    "version, described",
    [
        ("", "an unrecognised string of 0 characters"),
        ("v2.3.5", "an unrecognised string of 6 characters"),
        ("2.3.5\n", "an unrecognised string of 6 characters"),
        ("password=hunter2", "an unrecognised string of 16 characters"),
        ("9" * 5000, "an unrecognised string of 5000 characters"),
        ("2.3.5-" + "a" * 33, "an unrecognised string of 39 characters"),
        (None, "a non-string value of type NoneType"),
        (b"2.3.5", "a non-string value of type bytes"),
        (_Str("2.3.5"), "a non-string value of type _Str"),
    ],
)
def test_the_refusal_never_echoes_unrecognised_or_unbounded_text(version, described):
    assert describe_dolt_version(version) == described
    with pytest.raises(UnsupportedDoltVersion) as refused:
        require_supported_dolt_version(version)
    message = str(refused.value)
    assert described in message
    assert "hunter2" not in message
    assert len(message) < 200


# --- every call site: its own type and message, then the version seen ------------------------


class _Past(Exception):
    """The fake's answer to the first statement after the identity read: the check let it by."""


class _Cursor:
    """Answers the identity read with ``row`` and refuses every later statement."""

    def __init__(self, row):
        self.row = row
        self.statements = []

    def execute(self, sql, params=None):
        self.statements.append(sql)
        if len(self.statements) > 1:
            raise _Past(sql)

    def fetchone(self):
        return self.row

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _Connection:
    def __init__(self, cursor):
        self._cursor = cursor

    def cursor(self):
        return self._cursor

    def rollback(self):
        pass

    def commit(self):
        pass

    def close(self):
        pass


PRINCIPAL = "hq_runtime"
BINDING = {
    "user": PRINCIPAL,
    "database": PRINCIPAL,
    "host": "127.0.0.1",
    "port": 3306,
    "operation_timeout": 15,
}
SHA = "a" * 64


def _row(version, *, user=PRINCIPAL + "@%", database=PRINCIPAL, branch="main"):
    return (user, database, branch, version)


def _route():
    from beadhive.hq_sql_runtime import PrincipalBinding
    from beadhive.hq_sql_runtime_schema import inbox_table

    return PrincipalBinding(PRINCIPAL, "frame", "holder", "ref", 1, inbox_table(PRINCIPAL, 1), "fp")


def _opened(connection):
    return lambda *_a, **_k: (connection, math.inf)


def _receiver(connection):
    from beadhive.hq_sql_receiver import SqlTrustedReceiver

    receiver = object.__new__(SqlTrustedReceiver)
    receiver.settings = {"observer": BINDING}
    receiver._open = _opened(connection)
    return receiver


def _runtime(connection, monkeypatch):
    from beadhive import hq_sql_runtime
    from beadhive.hq_sql_runtime import SqlRuntimeAuthority

    monkeypatch.setattr(hq_sql_runtime, "connect", lambda *_a, **_k: connection)
    runtime = SqlRuntimeAuthority({"runtime": BINDING, "reader": BINDING}, broker=object())
    runtime._open = _opened(connection)
    return runtime


def _catalog_store(connection):
    from beadhive.hq_release_catalog import ReleaseCatalogStore

    return ReleaseCatalogStore(BINDING, broker=object(), connect=lambda *_a, **_k: connection)


def _operator(cursor):
    from beadhive.hq_sql_operator import SqlRuntimeOperator
    from beadhive.hq_storage_composition import runtime_statements

    operator = object.__new__(SqlRuntimeOperator)
    operator.settings = {"authority_writer": BINDING}
    return operator._identity(runtime_statements(cursor))


def _config(cursor):
    from beadhive.hq_sql_config import SqlFleetConfigRevisionStore

    store = object.__new__(SqlFleetConfigRevisionStore)
    store.settings = {"reader": BINDING}
    return store._identity(cursor, "reader")


def _recover(receiver):
    return receiver.recover_heartbeat(
        "request",
        request_sha256=SHA,
        principal=PRINCIPAL,
        frame_id="frame",
        holder_identity="holder",
        instance_ref="ref",
        epoch=1,
        audience="aud",
        signer_fingerprint="fp",
        expected_revision="rev",
    )


def _public_result(runtime):
    return runtime.read_public_result(
        "request", request_sha256=SHA, principal=_route(), audience="aud", expected_revision="rev"
    )


def _composite(runtime):
    return runtime.read_frame_composite(enforce=False)


#: ``site: (error type name, fixed mismatch message, call)``. ``call(cursor, monkeypatch)`` runs
#: the site's identity check on a connection whose cursor is ``cursor``. Every site that reads
#: ``DOLT_VERSION()`` is here; test_every_dolt_version_read_is_a_tested_site keeps it so.
SITES = {
    "config._identity": (
        "SqlConfigError",
        "HQ SQL principal, schema, branch or version mismatch",
        lambda c, mp: _config(c),
    ),
    "operator._identity": (
        "SqlOperatorError",
        "authority writer principal or endpoint mismatch",
        lambda c, mp: _operator(c),
    ),
    "receiver.accept_hive_lease": (
        "ReceiverError",
        "trusted observer principal or endpoint mismatch",
        lambda c, mp: _receiver(_Connection(c)).accept_hive_lease(PRINCIPAL, "request"),
    ),
    "receiver.accept_registration": (
        "ReceiverError",
        "trusted registration observer mismatch",
        lambda c, mp: _receiver(_Connection(c)).accept_registration(PRINCIPAL, "request"),
    ),
    "receiver.recover_heartbeat": (
        "ReceiverError",
        "trusted observer recovery endpoint mismatch",
        lambda c, mp: _recover(_receiver(_Connection(c))),
    ),
    "receiver.accept_heartbeat": (
        "ReceiverError",
        "trusted observer principal or endpoint mismatch",
        lambda c, mp: _receiver(_Connection(c)).accept_heartbeat(PRINCIPAL, "request"),
    ),
    "runtime._catalog_read": (
        "SqlRuntimeError",
        "release catalog endpoint identity mismatch",
        lambda c, mp: _runtime(_Connection(c), mp)._catalog_read(lambda sql: sql.head()),
    ),
    "runtime.fresh_config_head_fence": (
        "SqlRuntimeError",
        "fresh config fence observer mismatch",
        lambda c, mp: _runtime(_Connection(c), mp).fresh_config_head_fence("h", deadline=math.inf),
    ),
    "runtime.fresh_runtime_head_fence": (
        "SqlRuntimeError",
        "fresh runtime observer endpoint mismatch",
        lambda c, mp: _runtime(_Connection(c), mp).fresh_runtime_head_fence("h", deadline=math.inf),
    ),
    "runtime.fresh_public_observation_fence": (
        "SqlRuntimeError",
        "fresh public observation principal mismatch",
        lambda c, mp: _runtime(_Connection(c), mp).fresh_public_observation_fence(
            _route(), None, deadline=math.inf
        ),
    ),
    "runtime.fresh_hive_lease_fence": (
        "SqlRuntimeError",
        "fresh hive lease principal mismatch",
        lambda c, mp: _runtime(_Connection(c), mp).fresh_hive_lease_fence(
            "bh", None, deadline=math.inf
        ),
    ),
    "runtime.read_frame_composite": (
        "SqlRuntimeError",
        "frame composite endpoint identity mismatch",
        lambda c, mp: _composite(_runtime(_Connection(c), mp)),
    ),
    "runtime.read_peer_liveness": (
        "SqlRuntimeError",
        "peer liveness endpoint identity mismatch",
        lambda c, mp: _runtime(_Connection(c), mp).read_peer_liveness(
            "frame", "holder", "ref", enforce=False
        ),
    ),
    "runtime._require_runtime_identity": (
        "SqlRuntimeError",
        "HQ runtime principal, database, branch or version mismatch",
        lambda c, mp: _runtime(_Connection(c), mp)._require_runtime_identity(_statements(c)),
    ),
    "runtime.load_frame_binding": (
        "SqlRuntimeError",
        "HQ frame principal or runtime endpoint mismatch",
        lambda c, mp: _runtime(_Connection(c), mp).load_frame_binding(expected_head=None),
    ),
    "runtime.publish_inbox": (
        "SqlRuntimeError",
        "frame inbox principal or endpoint mismatch",
        lambda c, mp: _runtime(_Connection(c), mp).publish_inbox(
            "heartbeat", {}, binding=_route(), expected_head="h"
        ),
    ),
    "runtime.read_public_result": (
        "SqlRuntimeError",
        "public result principal or endpoint mismatch",
        lambda c, mp: _public_result(_runtime(_Connection(c), mp)),
    ),
    "release_catalog.ReleaseCatalogStore": (
        "CatalogError",
        "release catalog principal or endpoint mismatch",
        lambda c, mp: _catalog_store(_Connection(c)).rows(),
    ),
}


def _statements(cursor):
    from beadhive.hq_storage_composition import runtime_statements

    return runtime_statements(cursor)


def _error_type(name):
    from beadhive.hq_release_catalog import CatalogError
    from beadhive.hq_sql_config import SqlConfigError
    from beadhive.hq_sql_operator import SqlOperatorError
    from beadhive.hq_sql_receiver import ReceiverError
    from beadhive.hq_sql_runtime import SqlRuntimeError

    return {
        "CatalogError": CatalogError,
        "SqlConfigError": SqlConfigError,
        "SqlOperatorError": SqlOperatorError,
        "ReceiverError": ReceiverError,
        "SqlRuntimeError": SqlRuntimeError,
    }[name]


def _run(site, row, monkeypatch):
    """``(cursor, raised)``: the site run against ``row``; ``raised`` is ``None`` on return."""
    monkeypatch.delenv("BH_HQ_SQL_LIVENESS", raising=False)
    cursor = _Cursor(row)
    try:
        SITES[site][2](cursor, monkeypatch)
    except Exception as raised:  # noqa: BLE001 - the tests below judge what was raised
        return cursor, raised
    return cursor, None


@pytest.mark.parametrize("site", sorted(SITES))
@pytest.mark.parametrize("version", ["2.3.5", "2.7.7"])
def test_call_site_lets_the_supported_version_by(site, version, monkeypatch):
    _type, message, _call = SITES[site]
    cursor, raised = _run(site, _row(version), monkeypatch)
    assert cursor.statements[0] == IDENTITY_SQL
    # Past the identity check the site either returns or runs its next statement, which the
    # fake refuses; either way it never refuses the identity.
    assert raised is None or not str(raised).startswith(message), raised
    assert raised is None or len(cursor.statements) > 1, raised


@pytest.mark.parametrize("site", sorted(SITES))
@pytest.mark.parametrize(
    "version",
    [
        "2.7.8",
        "2.7.6",
        "2.3.4",
        "2.3.5-rc1",
        "v2.3.5",
        "2.7.7+local",
        "",
        "password=hunter2",
        None,
        b"2.3.5",
        235,
    ],
)
def test_call_site_refuses_an_unsupported_version_naming_it(site, version, monkeypatch):
    error, message, _call = SITES[site]
    cursor, raised = _run(site, _row(version), monkeypatch)
    assert type(raised) is _error_type(error), raised
    assert str(raised) == (
        f"{message}: Dolt server version {describe_dolt_version(version)} is not supported; "
        f"supported: {allowed_dolt_versions()}"
    )
    assert type(raised.__cause__) is UnsupportedDoltVersion
    assert "hunter2" not in str(raised)
    assert len(str(raised)) < 200
    # Refused at the identity read: nothing else ran, so nothing was begun, written or recorded.
    assert cursor.statements == [IDENTITY_SQL]


@pytest.mark.parametrize("site", sorted(SITES))
@pytest.mark.parametrize("version", ["2.3.5", "2.7.7"])
@pytest.mark.parametrize(
    "wrong",
    [{"user": "someone_else@%"}, {"database": "elsewhere"}, {"branch": "feature"}],
    ids=["principal", "database", "branch"],
)
def test_call_site_reports_an_identity_mismatch_exactly_as_before(
    site, version, wrong, monkeypatch
):
    # Checked before the version, with its own unchanged message and no version cause: a
    # principal, database or branch mismatch is never reported as a version problem.
    error, message, _call = SITES[site]
    cursor, raised = _run(site, _row(version, **wrong), monkeypatch)
    assert type(raised) is _error_type(error), raised
    assert str(raised) == message
    assert raised.__cause__ is None
    assert cursor.statements == [IDENTITY_SQL]


def test_the_identity_statement_reads_dolt_version_itself():
    from beadhive.hq_storage_composition import runtime_statements

    cursor = _Cursor(_row("2.3.5"))
    assert runtime_statements(cursor).identity() == _row("2.3.5")
    assert cursor.statements == [IDENTITY_SQL]


def test_refuse_unsupported_dolt_version_returns_for_the_supported_version():
    assert refuse_unsupported_dolt_version("2.3.5", RuntimeError, "m") is None


def test_refuse_unsupported_dolt_version_raises_the_given_type_chained():
    class SiteError(ValueError):
        pass

    with pytest.raises(SiteError) as refused:
        refuse_unsupported_dolt_version("2.3.5\n", SiteError, "site mismatch")
    assert str(refused.value) == (
        "site mismatch: Dolt server version an unrecognised string of 6 characters is not "
        "supported; supported: 2.3.5, 2.7.7"
    )
    assert type(refused.value.__cause__) is UnsupportedDoltVersion


# --- every DOLT_VERSION() read reaches the named check, and nothing else -----------------------

REPO = SRC.parents[1]
SINK = "refuse_unsupported_dolt_version"
IDENTITY_SQL = "SELECT CURRENT_USER(),DATABASE(),ACTIVE_BRANCH(),DOLT_VERSION()"
#: Modules whose code may not carry a version-shaped literal at all.
LITERAL_FREE = sorted([*SRC.glob("hq_sql_*.py"), SRC / "hq_release_catalog.py"])
_VERSION_LITERAL = re.compile(r"v?\d+\.\d+(?:\.\d+)+(?:[-+].*)?", re.DOTALL)
#: Version-shaped literals that are not Dolt versions, each with the reason it may stay.
_NOT_DOLT = {("hq_sql_transport.py", "1.1.2"): "the PyMySQL driver distribution pin"}
#: Text that marks a module as reading the server identity (and so scanned for reads).
_READS_IDENTITY = ("runtime_statements", "HqRuntimeStatements", ".identity()")
_FETCHES = {"fetchone", "fetchall", "fetchmany"}
_LEAVES = (ast.Return, ast.Break, ast.Continue, ast.Yield, ast.YieldFrom)


def _scanned():
    """Every first-party source file except the checker itself."""
    paths = [*SRC.rglob("*.py"), *REPO.glob("packages/*/src/**/*.py")]
    return sorted(p for p in paths if p.name != "dolt_server_version.py")


def _docstring_nodes(tree):
    docs = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = node.body
            if (
                body
                and isinstance(body[0], ast.Expr)
                and isinstance(body[0].value, ast.Constant)
                and isinstance(body[0].value.value, str)
            ):
                docs.add(id(body[0].value))
    return docs


def _strings(tree):
    """``(line, text)`` for each code-level string constant (docstrings aside)."""
    docs = _docstring_nodes(tree)
    return [
        (node.lineno, node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docs
    ]


def _parse(source):
    with warnings.catch_warnings():
        # hq_sql_session.py carries an invalid escape in a docstring; not this scan's business.
        warnings.simplefilter("ignore", SyntaxWarning)
        return ast.parse(source)


def _parents(tree):
    return {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}


def _scope(node, parents):
    while node in parents:
        node = parents[node]
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            return node
    return None


def _queries_version(scope):
    return scope is not None and any(
        "dolt_version" in text.lower() for _line, text in _strings(scope)
    )


def _is_read(node, parents):
    """A call that returns the identity row: ``X.identity()``, or a fetch in a function that
    runs ``DOLT_VERSION()`` itself."""
    if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
        return False
    if node.func.attr == "identity" and not node.args and not node.keywords:
        return True
    return node.func.attr in _FETCHES and _queries_version(_scope(node, parents))


def _sibling_list(statement, parents):
    holder = parents.get(statement)
    for field in ("body", "orelse", "finalbody"):
        block = getattr(holder, field, None)
        if isinstance(block, list) and statement in block:
            return block
    return []


def _is_sink(call):
    func = call.func
    name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", None)
    return name == SINK


def _identity_reads(tree):
    """``[(line, name, problem)]``: each identity read, the name its version is bound to (or
    ``None``), and why it does not reach the check (``None`` when it does)."""
    parents = _parents(tree)
    reads = []
    for node in ast.walk(tree):
        if not _is_read(node, parents):
            continue
        line, assign = node.lineno, parents.get(node)
        if not (
            isinstance(assign, ast.Assign)
            and assign.value is node
            and node.func.attr in {"identity", "fetchone"}
            and len(assign.targets) == 1
            and isinstance(assign.targets[0], ast.Tuple)
            and len(assign.targets[0].elts) == 4
            and all(isinstance(e, ast.Name) for e in assign.targets[0].elts)
        ):
            reads.append((line, None, "DOLT_VERSION() read not unpacked into four plain names"))
            continue
        target = assign.targets[0].elts[3]
        name, scope = target.id, _scope(node, parents)
        block = _sibling_list(assign, parents)
        after = block[block.index(assign) + 1 :] if assign in block else []
        sinks = [
            i
            for i, statement in enumerate(after)
            if isinstance(statement, ast.Expr)
            and isinstance(statement.value, ast.Call)
            and _is_sink(statement.value)
            and statement.value.args
            and isinstance(statement.value.args[0], ast.Name)
            and statement.value.args[0].id == name
        ]
        problem = None
        if not sinks:
            problem = f"`{name}` never reaches {SINK}(...) as a statement after the read"
        elif any(isinstance(n, _LEAVES) for s in after[: sinks[0]] for n in ast.walk(s)):
            problem = f"control can leave before `{name}` reaches {SINK}(...)"
        else:
            allowed = {id(after[i].value.args[0]) for i in sinks}
            for use in ast.walk(scope if scope is not None else tree):
                if not (isinstance(use, ast.Name) and use.id == name) or use is target:
                    continue
                if not isinstance(use.ctx, ast.Load):
                    problem = f"`{name}` is rebound after the read"
                elif id(use) not in allowed:
                    problem = f"`{name}` is used outside {SINK}(...) (line {use.lineno})"
                if problem:
                    break
        reads.append((line, name, problem))
    return reads


def _violations(source, path="<module>", *, literals=True):
    tree = _parse(source)
    name = Path(str(path)).name
    problems = []
    if literals:
        problems += [
            f"{path}:{line}: hard-coded version {text!r}"
            for line, text in _strings(tree)
            if _VERSION_LITERAL.fullmatch(text.strip()) and (name, text) not in _NOT_DOLT
        ]
    problems += [
        f"{path}:{line}: DOLT_VERSION() in SQL other than the identity read: {text[:60]!r}"
        for line, text in _strings(tree)
        if "dolt_version" in text.lower() and " ".join(text.split()) != IDENTITY_SQL
    ]
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and (node.module or "").endswith("dolt_server_version"):
            problems += [
                f"{path}:{node.lineno}: {alias.name} imported as {alias.asname}"
                for alias in node.names
                if alias.asname not in (None, alias.name)
            ]
        defined = (
            [node.name]
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            else [t.id for t in getattr(node, "targets", []) if isinstance(t, ast.Name)]
        )
        if SINK in defined:
            problems.append(f"{path}:{node.lineno}: {SINK} redefined")
    problems += [
        f"{path}:{line}: {problem}" for line, _name, problem in _identity_reads(tree) if problem
    ]
    return problems


def _relevant(source):
    return "dolt_version" in source.lower() or any(mark in source for mark in _READS_IDENTITY)


def test_no_module_reads_dolt_version_except_through_the_named_check():
    problems = []
    for path in _scanned():
        source = path.read_text()
        if path in LITERAL_FREE or _relevant(source):
            problems += _violations(source, path.relative_to(REPO), literals=path in LITERAL_FREE)
    assert problems == [], f"pass DOLT_VERSION() only to {SINK}:\n" + "\n".join(problems)


def test_every_dolt_version_read_is_a_tested_site():
    reads = {
        path.name: len(_identity_reads(_parse(path.read_text())))
        for path in _scanned()
        if _relevant(path.read_text())
    }
    # bh-bwo53 found sixteen, bh-arwla added the release catalog store, bh-gq3um the peer
    # liveness read. Each is a SITES entry above, so a new read needs a refusal test; fewer
    # means the scan stopped seeing reads.
    assert {name: count for name, count in reads.items() if count} == {
        "hq_sql_config.py": 1,
        "hq_sql_operator.py": 1,
        "hq_sql_receiver.py": 4,
        "hq_sql_runtime.py": 11,
        "hq_release_catalog.py": 1,
    }
    assert len(SITES) == 18


_READ = "    u, d, b, version = sql.identity()\n"
_SUNK = '    refuse_unsupported_dolt_version(version, E, "m")\n'


@pytest.mark.parametrize(
    "body, expected",
    [
        # the reviewer's two reproduced mutations of bh-bwo53
        (
            _READ + '    refuse_unsupported_dolt_version(version[:5], E, "m")\n',
            "never reaches",
        ),
        (_READ + '    if version[:4] != "2.3.":\n        raise E\n' + _SUNK, "used outside"),
        (
            _READ
            + "    if not (is_supported_dolt_version(version) or version == NEWER):\n"
            + "        raise E\n",
            "never reaches",
        ),
        (_READ + "    if version in EXTRA:\n        return\n" + _SUNK, "control can leave"),
        (_READ + _SUNK + "    if version == NEWER:\n        pass\n", "used outside"),
        # the reviewer's planted snippets
        (_READ + _SUNK + '    if re.match(r"2\\.", version):\n        pass\n', "used outside"),
        (_READ + _SUNK + '    if str.startswith(version, "2."):\n        pass\n', "used outside"),
        ("    row = sql.identity()\n    if row[3] != NEWER:\n        raise E\n", "not unpacked"),
        ("    if sql.identity()[3] != NEWER:\n        raise E\n", "not unpacked"),
        (_READ + "    is_supported_dolt_version(version)\n", "never reaches"),
        (
            '    c.execute("SELECT CURRENT_USER(),DATABASE(),ACTIVE_BRANCH(),DOLT_VERSION()")\n'
            "    rows = c.fetchall()\n",
            "not unpacked",
        ),
        (
            "    c.execute(\"SELECT 1 WHERE DOLT_VERSION() LIKE '2.%'\")\n",
            "DOLT_VERSION() in SQL other than the identity read",
        ),
        # what bh-bwo53's scan already caught
        (_READ + _SUNK + '    if version != "2.3.5":\n        raise E\n', "hard-coded version"),
        (_READ + _SUNK + '    PIN = "2.7.7"\n', "hard-coded version '2.7.7'"),
        ("    u, d, b, _version = sql.identity()\n", "`_version` never reaches"),
        (
            "    u, d, b, v = sql.identity()\n    refuse_unsupported_dolt_version(u, E, 'm')\n",
            "`v`",
        ),
        (
            '    c.execute("SELECT CURRENT_USER(),DATABASE(),ACTIVE_BRANCH(),DOLT_VERSION()")\n'
            "    a, b2, d2, version2 = c.fetchone()\n",
            "`version2` never reaches",
        ),
        ("    u, d, b, row[0] = sql.identity()\n", "not unpacked"),
        # ways round the sink itself
        (_READ + "    if FLAG:\n" + "    " + _SUNK, "never reaches"),
        (_READ + "    try:\n    " + _SUNK + "    except E:\n        pass\n", "never reaches"),
        (_READ + "    version = NEWER\n" + _SUNK, "rebound"),
        (_READ + _SUNK + "    use(version)\n", "used outside"),
        (
            "from .dolt_server_version import is_supported_dolt_version as "
            "refuse_unsupported_dolt_version\n" + _READ + _SUNK,
            "imported as",
        ),
        ("refuse_unsupported_dolt_version = print\n" + _READ + _SUNK, "redefined"),
    ],
    ids=[
        "reviewer-prefix-slice-in-check",
        "reviewer-prefix-slice-compare",
        "reviewer-named-constant-or-ed",
        "named-constant-early-return",
        "named-constant-compare",
        "re-match",
        "str-startswith",
        "read-by-index",
        "subscripted-read",
        "discarded-check",
        "fetchall",
        "sql-side-like",
        "not-equal-literal",
        "module-constant",
        "underscore-name",
        "check-on-wrong-name",
        "unchecked-fetchone",
        "non-name-target",
        "conditional-check",
        "swallowed-check",
        "rebound-name",
        "version-passed-elsewhere",
        "aliased-import",
        "redefined-check",
    ],
)
def test_the_scan_catches_a_planted_violation(body, expected):
    if body.startswith(("from ", "refuse_")):
        head, _, rest = body.partition("\n")
        source = head + "\ndef f(sql, c, E):\n" + rest
    else:
        source = "def f(sql, c, E):\n" + body
    problems = _violations(source)
    assert any(expected in problem for problem in problems), problems


def test_the_scan_accepts_the_named_check():
    source = (
        "from .dolt_server_version import refuse_unsupported_dolt_version\n"
        "def f(sql, binding):\n"
        '    """Measured on Dolt 2.3.5."""\n'
        "    user, database, branch, version = sql.identity()\n"
        '    observer = binding["observer"]\n'
        '    if not user.startswith(observer["user"] + "@") or branch != "main":\n'
        '        raise E("trusted observer principal or endpoint mismatch")\n'
        '    refuse_unsupported_dolt_version(version, E, "trusted observer principal mismatch")\n'
        "    return sql.head()\n"
        "def g(c):\n"
        f'    c.execute("{IDENTITY_SQL}")\n'
        "    principal, database, branch, version = c.fetchone()\n"
        "    if branch != 'main':\n"
        "        raise E('m')\n"
        "    refuse_unsupported_dolt_version(version, E, 'm')\n"
    )
    assert _violations(source) == []
