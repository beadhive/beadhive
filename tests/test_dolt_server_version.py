"""The one supported-Dolt-server-version check behind every HQ SQL identity fence (bh-bwo53).

``beadhive.dolt_server_version`` replaced sixteen ``version != "2.3.5"`` literals in
``hq_sql_config``, ``hq_sql_operator``, ``hq_sql_receiver`` and ``hq_sql_runtime``. These tests
pin three things: the accepted set is still exactly 2.3.5 (nothing was widened), the check is
fail-closed at its boundaries, and no HQ SQL module grows a hard-coded Dolt version comparison
again or reads ``DOLT_VERSION()`` without passing it through the named check.
"""

from __future__ import annotations

import ast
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
    require_supported_dolt_version,
)

SRC = Path(__file__).resolve().parents[1] / "src" / "beadhive"
HQ_SQL_MODULES = sorted(SRC.glob("hq_sql_*.py"))
CHECK = "is_supported_dolt_version"


class _Str(str):
    """A ``str`` subclass: no SQL driver returns one, so the check refuses it."""


# --- the accepted set and its boundaries ------------------------------------------------------


def test_the_accepted_set_is_still_exactly_2_3_5():
    # Widening this is a deliberate edit after the write-guard and canary work (bh-rvznw,
    # bh-9adc1, bh-6q7g3), never a side effect.
    assert frozenset({"2.3.5"}) == SUPPORTED_DOLT_SERVER_VERSIONS
    assert isinstance(SUPPORTED_DOLT_SERVER_VERSIONS, frozenset)
    assert allowed_dolt_versions() == "2.3.5"


def test_the_supported_version_is_accepted():
    assert is_supported_dolt_version("2.3.5") is True
    assert require_supported_dolt_version("2.3.5") == "2.3.5"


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
        "2.7.7",
        "3.0.0",
        "1.3.5",
        # pre-release and build suffixes
        "2.3.5-rc1",
        "2.3.5-alpha",
        "2.3.5-",
        "2.3.5+build.7",
        "2.3.5-SNAPSHOT",
        # malformed and padded forms
        "v2.3.5",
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
    monkeypatch.setattr(dsv, "SUPPORTED_DOLT_SERVER_VERSIONS", frozenset({"2.3.5", "2.7.7"}))
    assert is_supported_dolt_version("2.7.7")
    assert is_supported_dolt_version("2.3.5")
    assert not is_supported_dolt_version("2.7.6")
    assert not is_supported_dolt_version("2.7.7-rc1")
    assert allowed_dolt_versions() == "2.3.5, 2.7.7"


# --- the error names what was seen and what is allowed, boundedly ----------------------------


def test_the_refusal_names_the_version_seen_and_the_versions_allowed():
    with pytest.raises(UnsupportedDoltVersion) as refused:
        require_supported_dolt_version("2.7.7")
    assert str(refused.value) == ("Dolt server version '2.7.7' is not supported; supported: 2.3.5")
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


# --- call sites keep their exception type and fixed, version-free message ---------------------


class _Cursor:
    def __init__(self, row):
        self.row = row

    def execute(self, sql, params=None):
        self.sql = sql

    def fetchone(self):
        return self.row


BINDING = {"user": "hq_runtime", "database": "hq_runtime"}


def _row(version):
    return ("hq_runtime@%", "hq_runtime", "main", version)


def _operator():
    from beadhive.hq_sql_operator import SqlRuntimeOperator

    operator = object.__new__(SqlRuntimeOperator)
    operator.settings = {"authority_writer": BINDING}
    return operator


def _runtime():
    from beadhive.hq_sql_runtime import SqlRuntimeAuthority

    return SqlRuntimeAuthority({"runtime": BINDING}, broker=object())


def _config():
    from beadhive.hq_sql_config import SqlFleetConfigRevisionStore

    store = object.__new__(SqlFleetConfigRevisionStore)
    store.settings = {"reader": BINDING}
    return store


def _call(site, version):
    from beadhive.hq_storage_composition import runtime_statements

    cursor = _Cursor(_row(version))
    if site == "operator":
        return _operator()._identity(runtime_statements(cursor))
    if site == "runtime":
        return _runtime()._require_runtime_identity(runtime_statements(cursor))
    return _config()._identity(cursor, "reader")


def _site_error(site):
    from beadhive.hq_sql_config import SqlConfigError
    from beadhive.hq_sql_operator import SqlOperatorError
    from beadhive.hq_sql_runtime import SqlRuntimeError

    return {
        "operator": (SqlOperatorError, "authority writer principal or endpoint mismatch"),
        "runtime": (
            SqlRuntimeError,
            "HQ runtime principal, database, branch or version mismatch",
        ),
        "config": (SqlConfigError, "HQ SQL principal, schema, branch or version mismatch"),
    }[site]


SITES = ["operator", "runtime", "config"]


@pytest.mark.parametrize("site", SITES)
def test_call_site_accepts_the_supported_version(site):
    assert _call(site, "2.3.5") is None


@pytest.mark.parametrize("site", SITES)
@pytest.mark.parametrize("version", ["2.7.7", "2.3.5-rc1", "", None, b"2.3.5"])
def test_call_site_refuses_with_its_own_type_and_fixed_message(site, version):
    error_type, message = _site_error(site)
    with pytest.raises(error_type) as refused:
        _call(site, version)
    assert type(refused.value) is error_type
    assert str(refused.value) == message
    assert not isinstance(refused.value, UnsupportedDoltVersion)


# --- no hard-coded Dolt version comparison in the HQ SQL modules -------------------------------

_VERSION_LITERAL = re.compile(r"v?\d+\.\d+(?:\.\d+)+(?:[-+].*)?", re.DOTALL)
#: Version-shaped literals that are not Dolt versions, each with the reason it may stay.
_NOT_DOLT = {("hq_sql_transport.py", "1.1.2"): "the PyMySQL driver distribution pin"}
_STRING_TESTS = {"startswith", "endswith", "match", "fullmatch", "search", "split", "partition"}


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


def _version_literals(tree):
    """Every code-level string constant shaped like a dotted Dolt version (docstrings aside)."""
    docs = _docstring_nodes(tree)
    found = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and id(node) not in docs
            and _VERSION_LITERAL.fullmatch(node.value.strip())
        ):
            found.append((node.lineno, node.value))
    return found


def _dolt_version_unpacks(tree):
    """``(function, line, name)`` for each 4-tuple identity read whose version is bound to a
    name: ``... = sql.identity()``, or a ``fetchone()`` in a function that runs
    ``DOLT_VERSION()`` itself."""
    reads = []
    for func in ast.walk(tree):
        if not isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        queries_version = any(
            isinstance(n, ast.Constant) and isinstance(n.value, str) and "DOLT_VERSION()" in n.value
            for n in ast.walk(func)
        )
        for node in ast.walk(func):
            if not (
                isinstance(node, ast.Assign)
                and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Tuple)
                and len(node.targets[0].elts) == 4
                and isinstance(node.value, ast.Call)
                and isinstance(node.value.func, ast.Attribute)
            ):
                continue
            method = node.value.func.attr
            if method == "identity" or (method == "fetchone" and queries_version):
                last = node.targets[0].elts[3]
                name = last.id if isinstance(last, ast.Name) else None
                reads.append((func, node.lineno, name))
    return reads


def _checked_names(func):
    return {
        arg.id
        for node in ast.walk(func)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == CHECK
        for arg in node.args
        if isinstance(arg, ast.Name)
    }


def _parse(source):
    with warnings.catch_warnings():
        # hq_sql_session.py carries an invalid escape in a docstring; not this scan's business.
        warnings.simplefilter("ignore", SyntaxWarning)
        return ast.parse(source)


def _violations(source, path="<module>"):
    tree = _parse(source)
    problems = [
        f"{path}:{line}: hard-coded version {value!r}"
        for line, value in _version_literals(tree)
        if (Path(str(path)).name, value) not in _NOT_DOLT
    ]
    for node in ast.walk(tree):
        if isinstance(node, ast.Compare):
            for side in (node.left, *node.comparators):
                if isinstance(side, ast.Name) and side.id == "version":
                    for other in (node.left, *node.comparators):
                        if isinstance(other, ast.Constant) and isinstance(other.value, str):
                            problems.append(
                                f"{path}:{node.lineno}: `version` compared to {other.value!r}"
                            )
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in _STRING_TESTS
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "version"
        ):
            problems.append(f"{path}:{node.lineno}: `version.{node.func.attr}(...)`")
    for func, line, name in _dolt_version_unpacks(tree):
        if name is None:
            problems.append(f"{path}:{line}: DOLT_VERSION() bound to a non-name target")
        elif not name.startswith("_") and name not in _checked_names(func):
            problems.append(f"{path}:{line}: DOLT_VERSION() as `{name}` never reaches {CHECK}")
    return problems


def test_the_hq_sql_modules_have_no_hard_coded_dolt_version_comparison():
    assert HQ_SQL_MODULES, "no hq_sql_*.py modules found"
    problems = [
        problem
        for path in HQ_SQL_MODULES
        for problem in _violations(path.read_text(), path.relative_to(SRC.parents[1]))
    ]
    assert problems == [], "use beadhive.dolt_server_version, not a literal:\n" + "\n".join(
        problems
    )


def test_every_hq_sql_dolt_version_read_goes_through_the_named_check():
    reads = [
        (path.name, line)
        for path in HQ_SQL_MODULES
        for _func, line, name in _dolt_version_unpacks(_parse(path.read_text()))
        if name and not name.startswith("_")
    ]
    # bh-bwo53 found sixteen; more is fine (each new one is checked above), fewer means the scan
    # stopped seeing the reads and would pass vacuously.
    assert len(reads) >= 16, reads
    assert {name for name, _line in reads} == {
        "hq_sql_config.py",
        "hq_sql_operator.py",
        "hq_sql_receiver.py",
        "hq_sql_runtime.py",
    }


_CHECKED = "    u, d, b, version = sql.identity()\n    if not is_supported_dolt_version(version):\n"
_CHECKED += "        raise E\n"


@pytest.mark.parametrize(
    "body, expected",
    [
        ('    if version != "2.3.5":\n        raise E\n', "hard-coded version '2.3.5'"),
        ('    if version == "2.7.7-rc1":\n        pass\n', "hard-coded version '2.7.7-rc1'"),
        ('    if version in ("2.3.5", "2.7.7"):\n        pass\n', "hard-coded version '2.7.7'"),
        ('    if version != PIN:\n        pass\nPIN = "2.7.7"\n', "hard-coded version"),
        ('    if version >= "2":\n        pass\n', "`version` compared to '2'"),
        ('    if not version.startswith("2."):\n        raise E\n', "`version.startswith(...)`"),
        ("    u, d, b, version3 = sql.identity()\n", "`version3` never reaches"),
        ("    u, d, b, v = sql.identity()\n    is_supported_dolt_version(u)\n", "never reaches"),
        (
            '    c.execute("SELECT DOLT_VERSION()")\n    a, b2, d2, version2 = c.fetchone()\n',
            "`version2` never reaches",
        ),
        ("    u, d, b, row[0] = sql.identity()\n", "non-name target"),
    ],
    ids=[
        "not-equal-literal",
        "suffixed-literal",
        "membership-literals",
        "module-constant",
        "ordering-compare",
        "prefix-test",
        "unchecked-read",
        "check-on-wrong-name",
        "unchecked-fetchone",
        "non-name-target",
    ],
)
def test_the_scan_catches_a_planted_violation(body, expected):
    problems = _violations("def f(sql, c):\n" + _CHECKED + body)
    assert any(expected in problem for problem in problems), problems


def test_the_scan_accepts_the_named_check():
    source = (
        "def f(sql):\n"
        "    u, d, b, version = sql.identity()\n"
        "    if not is_supported_dolt_version(version):\n"
        "        raise E\n"
        'def g(sql):\n    """Measured on Dolt 2.3.5."""\n    u, d, b, _version = sql.identity()\n'
    )
    assert _violations(source) == []
