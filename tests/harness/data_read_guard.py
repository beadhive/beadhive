"""The data-read guard: find tests that read the checkout as data (bh-063kta).

Design: ``docs/spikes/bh-i6gua.8-repo-host-data-readers.md`` (S2), "Proposed marker and check".
Registered through the root conftest's ``pytest_plugins``. The mode is read ONCE per process from
``BH_DATA_READ_GUARD``:

``off`` (default)
    Nothing is installed: no audit hook, no runtest hooks. The only thing that runs is the
    ``@reads_repo_fixture`` marker propagation, and only when some fixture is decorated.
``report``
    One ``sys.addaudithook`` per process that runs tests (each xdist worker, or the single
    process). Every finding is recorded and nothing ever fails. The controller (or the single
    process) merges the per-test findings that the workers attach to their teardown reports and
    writes ONE JSON report (schema :data:`SCHEMA`) to ``$BH_DATA_READ_GUARD_REPORT``, or to
    ``$BH_TEST_REPORT_DIR/data-read-guard.json`` when only the validation drop zone is set, plus a
    human summary in the terminal.
``enforce``
    The same recording; an unmarked test that read the checkout, or a marked test that read
    outside its globs, fails at teardown with the S2 message, and a test module whose import read
    the checkout without a module ``pytestmark`` fails at collection. Host reads and markers that
    saw no read are summary warnings only. No recipe switches this on yet (bh-i9pldi does).

Declarations (``pyproject.toml`` markers):

* ``@pytest.mark.reads_repo(paths=[...])`` - globs relative to the repository root. ``**`` spans
  directories, ``*`` stays inside one, and a plain path also covers everything below it. Git
  state is named with a ``git:`` pseudo-path (``git:HEAD``, ``git:index``, ``git:objects``); any
  ``git:`` declaration covers every git read and every git spawn on the checkout.
* ``@pytest.mark.reads_host(kinds=[...])`` - disclosure only (:data:`HOST_KINDS`).
* :func:`reads_repo_fixture` - a fixture's declaration, applied to every item whose fixture
  closure contains the fixture (``pytest_collection_modifyitems``).
* A module ``pytestmark = pytest.mark.reads_repo(...)`` covers its import-time reads.

Classification is probe v3's (``sel8_audit.py``), ported: the checkout root is
``config.rootpath`` plus every other spelling of it (symlinks, and the fence's bind of the
checkout next to the editable install's ``sys.path`` spelling, matched by inode); the git
directory is ``git rev-parse --git-common-dir``; the reader is the innermost frame inside the
checkout. Filtered as false positives: FP1 bare relative ``os.open``
(``dir_fd`` walks), FP2 the root ``/``, FP3 ``importlib.metadata`` / ``pkgutil`` scans and
listings of ``sys.path`` entries, FP4 host paths that do not exist, FP5 import machinery and
assertion rewriting (only when it sits inside the innermost checkout frame, so a module's own
top-level ``open()`` / ``Path.open()`` / ``os.listdir`` at import is still seen), FP6 product
code reading its own package resources, FP7/FP9 by the spawn rule below, FP8 by
reader site (:data:`NOISE_SITES`). Two exemptions: ``tests/fixtures/**``, and a ``linecache``
read of the ``.py`` source of a module in the test module's static import closure.
``linecache`` is cleared at each test's setup so the first source read reaches the hook.

The fail-closed spawn rule (verdict condition 1): a ``git``, ``just``, ``bh``,
``python -m beadhive`` or repo-script spawn whose cwd or target is the checkout counts as a
read, unless the git call is ``--global``/``--system`` (a ``git-global`` host read),
``config --file`` outside the checkout, ``--version``, ``check-ref-format`` or the external
``git workspace`` command. What it reads: ``git:<subcommand>`` for git; ``**`` (whole tree)
for a ``bh`` or ``python -m beadhive`` child, a repo script (it lives in the checkout, so the
checkout is always its target) and a ``just`` that runs recipes or evaluates the justfile
(``--dry-run`` included), because those children's reads are invisible in-process; only a
``just`` introspection flag (``--list``, ``--summary``, ``--dump``, ``--show``,
``--variables``, ``--groups``) reads just ``justfile``. A ``tests/fixtures`` script is exempt
like a fixture read. Directories excluded from the checkout (``.venv``, an in-checkout
basetemp) are not the checkout for spawns either.

Attribution (verdict condition 2): a read made while a fixture is being set up is also recorded
against that fixture, and a shared-scope fixture's reads apply to every later item on the worker
whose closure contains it, so the outcome does not depend on which test set it up first. A read
made by a checkout module's top-level code while it is being imported (its ``<module>`` frame's
caller is import machinery or assertion rewriting, not ``runpy``/``exec``) is that module's
import-time read, whichever test or collection imported it first. Only a test module's
import-time reads fail (enforce) or call for a module ``pytestmark``; harness, conftest and
product modules' are reported under ``import_time`` and counted as ``import_time_other_modules``.
The static backstop (condition 3) is ``scripts/check_data_read_anchors.py``.
"""

from __future__ import annotations

import ast
import contextlib
import json
import linecache
import os
import re
import subprocess
import sys
import tempfile
import threading
import urllib.parse
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

MODE_ENV = "BH_DATA_READ_GUARD"
REPORT_ENV = "BH_DATA_READ_GUARD_REPORT"
REPORT_DIR_ENV = "BH_TEST_REPORT_DIR"
REPORT_NAME = "data-read-guard.json"
SCHEMA = "bh.data-read-guard.report/v1"
MODES = ("off", "report", "enforce")
HOST_KINDS = ("proc", "sys", "etc", "bh-home", "home", "git-global", "other")
#: The attribute a worker's teardown report carries to the controller (xdist serializes it).
REPORT_ATTR = "data_read_guard"
#: Distinct paths kept per test and per bucket; the rest are counted, not listed.
MAX_PATHS = 20
#: FP8: reads whose innermost checkout frame is one of these (file, function) sites are noise.
NOISE_SITES = frozenset({("src/beadhive/log.py", "emit")})

# The hook keeps the real functions: a test may monkeypatch any of these while the hook runs,
# and every call the hook path makes goes through these names (N1).
_getcwd = os.getcwd
_realpath = os.path.realpath
_abspath = os.path.abspath
_exists = os.path.exists
_isfile = os.path.isfile
_open = open

_FIXTURE_ATTR = "_bh_reads_repo_paths"
_DECORATED: list[object] = []
_PATH_EVENTS = frozenset({"open", "os.listdir", "os.scandir", "glob.glob", "glob.glob/2"})
_PROC_EVENTS = frozenset({"subprocess.Popen", "os.posix_spawn", "os.exec", "os.system"})
_HANDLED = _PATH_EVENTS | _PROC_EVENTS | {"sqlite3.connect"}
_REPO_EXCLUDED_DIRS = (
    ".venv",
    ".pytest_cache",
    "node_modules",
    "target",
    ".mypy_cache",
    ".ruff_cache",
    ".pants.d",
)
_RESOURCE_RE = re.compile(r"^(src/beadhive|packages/[^/]+/src/[^/]+)(/|$)")
_IMPORT_FRAMES = ("<frozen importlib", "<frozen zipimport")
_IMPORT_FRAME_PARTS = ("_pytest/assertion/rewrite", "/importlib/metadata/")
#: How far :func:`_import_frame` looks for machinery before giving up (no checkout frame met).
_IMPORT_SCAN_DEPTH = 40
#: ``just`` flags that only parse the justfile: no recipe runs, no backtick is evaluated.
_JUST_INTROSPECTION = frozenset(
    {"-l", "--list", "--summary", "--dump", "-s", "--show", "--variables", "--groups"}
)
#: ``just`` options that take one separate value (skipped so the value is not read as the recipe).
_JUST_VALUE_OPTIONS = frozenset(
    {
        "-c",
        "--command",
        "--color",
        "--chooser",
        "--command-color",
        "--dotenv-filename",
        "--dotenv-path",
        "-E",
        "--shell",
        "--shell-arg",
        "--list-heading",
        "--list-prefix",
        "--timestamp-format",
        "--dump-format",
        "--completions",
        "--fmt-width",
    }
)
#: ``just --set NAME VALUE`` takes two.
_JUST_TWO_VALUE_OPTIONS = frozenset({"--set"})
#: ``python`` options whose value is the next argv word (``-W x``, ``-X dev``), not the script.
_PYTHON_VALUE_OPTIONS = frozenset({"-W", "-X", "-Q", "--check-hash-based-pycs"})
_GIT_EXEMPT_SUBCOMMANDS = frozenset({"", "version", "help", "check-ref-format", "workspace"})
_GIT_VALUE_OPTIONS = frozenset({"-C", "-c", "--git-dir", "--work-tree", "--namespace"})


# --------------------------------------------------------------------------- declarations


def reads_repo_fixture(*, paths: Sequence[str]):
    """Declare that a fixture reads checkout ``paths``; every item using it gets the marker.

    Works on either side of ``@pytest.fixture``.
    """
    globs = _as_globs(paths)

    def decorate(obj):
        target = getattr(obj, "_fixture_function", obj)
        setattr(target, _FIXTURE_ATTR, globs)
        _DECORATED.append(target)
        return obj

    return decorate


def _as_globs(paths: object) -> tuple[str, ...]:
    if isinstance(paths, str):
        return (paths,)
    try:
        return tuple(str(p) for p in paths)  # type: ignore[union-attr]
    except TypeError:
        return ()


def marker_globs(markers: Iterable[pytest.Mark]) -> tuple[str, ...] | None:
    """The union of ``reads_repo`` paths over ``markers``; ``None`` when there is no marker."""
    found = False
    globs: list[str] = []
    for mark in markers:
        if mark.name != "reads_repo":
            continue
        found = True
        globs.extend(_as_globs(mark.kwargs.get("paths", mark.args[0] if mark.args else ())))
    return tuple(dict.fromkeys(globs)) if found else None


def marker_host_kinds(markers: Iterable[pytest.Mark]) -> frozenset[str]:
    """Host kinds disclosed by ``reads_host``; a bare marker discloses every kind."""
    kinds: set[str] = set()
    for mark in markers:
        if mark.name == "reads_host":
            given = _as_globs(mark.kwargs.get("kinds", mark.args[0] if mark.args else ()))
            kinds.update(given or HOST_KINDS)
    return frozenset(kinds)


def _glob_regex(glob: str) -> re.Pattern[str]:
    glob = glob.strip().rstrip("/") or "**"
    if glob.startswith("./"):
        glob = glob[2:]
    out = []
    i = 0
    while i < len(glob):
        if glob.startswith("/**", i) and i + 3 == len(glob):
            out.append("(/.*)?")
            i += 3
        elif glob.startswith("**/", i):
            out.append("(.*/)?")
            i += 3
        elif glob.startswith("**", i):
            out.append(".*")
            i += 2
        elif glob[i] == "*":
            out.append("[^/]*")
            i += 1
        elif glob[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(glob[i]))
            i += 1
    body = "".join(out)
    if not any(c in glob for c in "*?"):
        body += "(/.*)?"
    return re.compile(body + r"\Z")


def covers(globs: Sequence[str], path: str) -> bool:
    """True when a declared glob covers a recorded read ``path``.

    A ``git:`` declaration covers every ``git:`` read; ``**`` covers everything.
    """
    for glob in globs:
        if glob in ("**", "*/**"):
            return True
        if path.startswith("git:"):
            if glob.startswith("git:"):
                return True
            continue
        if glob.startswith("git:"):
            continue
        if _glob_regex(glob).match(path):
            return True
    return False


# --------------------------------------------------------------------------- classification


def _decode(path: object) -> str | None:
    if path is None or isinstance(path, int):
        return None
    try:
        path = os.fspath(path)  # type: ignore[arg-type]
    except TypeError:
        return None
    if isinstance(path, bytes):
        path = path.decode("utf-8", "replace")
    return path or None


def sqlite_database_path(database: str | None) -> str | None:
    """The file a ``sqlite3.connect`` database argument names.

    The ``sqlite3.connect`` audit event carries the database string but not ``uri=``, so a
    SQLite ``file:`` URI (``file:/abs/x.db?mode=ro``) would otherwise be read as a cwd-relative
    path spelled ``file:...`` and land in the checkout. The URI is decoded the way SQLite reads
    it: the ``?query`` and ``#fragment`` are dropped, an empty or ``localhost`` authority is
    removed and ``%XX`` escapes are decoded; a relative ``file:x.db`` stays relative, and an
    in-memory database (``mode=memory``, ``file::memory:``) names no file. This only spells the
    path; :meth:`Checkout.classify` still decides, so a URI naming a checkout file is a checkout
    read. Anything else (no ``file:`` prefix, or a remote authority SQLite refuses) is returned
    unchanged.
    """
    if database is None or not database.startswith("file:"):
        return database
    rest, _, query = database[len("file:") :].split("#", 1)[0].partition("?")
    if ("mode", "memory") in urllib.parse.parse_qsl(query):
        return None
    if rest.startswith("//"):
        authority, _, path = rest[2:].partition("/")
        if authority not in ("", "localhost"):
            return database
        rest = "/" + path
    return urllib.parse.unquote(rest) or None


def _aliases_of(root: str) -> list[str]:
    """Other spellings of ``root`` that name the same directory.

    ``$PWD`` keeps a symlinked spelling, and inside the hermetic fence the checkout is bound at
    one path while the editable install's ``sys.path`` entries spell another (the same inode
    through ``/``), so ``realpath`` alone cannot relate them.
    """
    try:
        target = os.stat(root)
    except OSError:
        return []
    candidates = {os.environ.get("PWD") or "", os.getcwd()}
    for entry in sys.path:
        path = os.path.normpath(os.path.abspath(entry or "."))
        for _ in range(8):
            candidates.add(path)
            parent = os.path.dirname(path)
            if parent == path:
                break
            path = parent
    found = []
    for candidate in sorted(c for c in candidates if c and c != "/"):
        try:
            st = os.stat(candidate)
        except OSError:
            continue
        if (st.st_dev, st.st_ino) == (target.st_dev, target.st_ino):
            found.append(os.path.normpath(candidate))
    return found


@dataclass
class Checkout:
    """Where the checkout, its git directory and the host's interesting paths are."""

    roots: tuple[str, ...]
    gitdirs: tuple[str, ...] = ()
    home: str = ""
    bh_homes: tuple[str, ...] = ()
    excluded: tuple[str, ...] = ()
    host_excluded: tuple[str, ...] = ()
    _real_dirs: dict[str, str] = field(default_factory=dict, repr=False)
    _frames: dict[str, str | None] = field(default_factory=dict, repr=False)

    @classmethod
    def discover(cls, root: Path, *, basetemp: str | None = None) -> Checkout:
        given = os.path.normpath(os.path.abspath(str(root)))
        real = os.path.realpath(given)
        # Aliases of the root through symlinks (``$PWD`` keeps the symlinked spelling). Paths
        # spelled through any other alias are resolved by :meth:`_resolve`.
        aliases = [given, real, *_aliases_of(given)]
        roots = tuple(dict.fromkeys(aliases))
        gitdirs: list[str] = []
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            out = subprocess.run(
                ["git", "rev-parse", "--git-common-dir"],
                cwd=given,
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            if out.returncode == 0 and out.stdout.strip():
                g = os.path.normpath(os.path.join(given, out.stdout.strip()))
                gitdirs = list(dict.fromkeys([g, os.path.realpath(g)]))
        home = os.path.normpath(os.path.expanduser("~"))
        bh = os.path.join(home, ".beadhive")
        bh_homes = tuple(dict.fromkeys([bh, os.path.realpath(bh)]))
        excluded = [os.path.join(r, d) + "/" for r in roots for d in _REPO_EXCLUDED_DIRS]
        if basetemp:
            b = os.path.normpath(os.path.abspath(basetemp))
            excluded += [b + "/", os.path.realpath(b) + "/"]
        host_ex = {
            "/tmp/",
            "/usr/",
            "/lib/",
            "/lib64/",
            "/dev/",
            "/nix/",
            "/bin/",
            "/opt/",
            os.path.normpath(tempfile.gettempdir()) + "/",
            os.path.normpath(sys.prefix) + "/",
            os.path.normpath(sys.base_prefix) + "/",
            os.path.realpath(sys.base_prefix) + "/",
            os.path.join(home, ".cache") + "/",
            os.path.join(home, ".local/share/uv") + "/",
        }
        for var in ("TMPDIR", "PYTEST_DEBUG_TEMPROOT", "UV_CACHE_DIR"):
            if os.environ.get(var):
                host_ex.add(os.path.normpath(os.environ[var]) + "/")
        return cls(
            roots=roots,
            gitdirs=tuple(gitdirs),
            home=home,
            bh_homes=bh_homes,
            excluded=tuple(excluded),
            host_excluded=tuple(sorted(host_ex)),
        )

    def relative(self, path: str) -> str | None:
        """``path`` (absolute, normalized) relative to the checkout, or ``git:<rel>``."""
        for root in self.roots:
            if path == root:
                return "."
            if path.startswith(root + "/"):
                return path[len(root) + 1 :]
        for gitdir in self.gitdirs:
            if path == gitdir:
                return "git:"
            if path.startswith(gitdir + "/"):
                return "git:" + path[len(gitdir) + 1 :]
        return None

    def in_checkout(self, path: str) -> bool:
        """``path`` is inside the checkout and not under an excluded directory.

        Excluded directories (``.venv``, the pytest basetemp when it sits in the checkout, ...)
        are not the checkout for the spawn rule either: a ``bh`` started in a test's
        ``tmp_path`` reads that scratch tree, not the repository (N5).
        """
        rel = self.relative(path)
        if rel is None:
            return False
        return rel.startswith("git:") or not (path + "/").startswith(self.excluded)

    def _resolve(self, path: str) -> str | None:
        """``path`` with its directory's symlinks resolved, when that changes it (cached)."""
        directory, name = os.path.split(path)
        real = self._real_dirs.get(directory)
        if real is None:
            if len(self._real_dirs) > 100_000:
                self._real_dirs.clear()
            real = _realpath(directory)
            self._real_dirs[directory] = real
        return None if real == directory else os.path.join(real, name)

    def frame_rel(self, filename: str) -> str | None:
        """A code object's file relative to the checkout (cached; pytest's rewritten ``.pyc``
        keeps the ``co_filename`` it was compiled with, which may be a symlinked alias)."""
        try:
            return self._frames[filename]
        except KeyError:
            pass
        rel = None
        if filename.startswith("/"):
            rel = self.relative(filename)
            if rel is None:
                real = _realpath(filename)
                rel = self.relative(real) if real != filename else None
            if rel is not None and (
                rel.startswith("git:") or rel.split("/", 1)[0] in _REPO_EXCLUDED_DIRS
            ):
                rel = None
        self._frames[filename] = rel
        return rel

    def classify(self, path: str) -> tuple[str, str] | None:
        """``("checkout", rel)``, ``("host", kind)`` or ``None`` for an absolute ``path``."""
        if path.endswith(".pyc") or "/__pycache__/" in path:
            return None
        rel = self.relative(path)
        if rel is None and path != "/" and not path.startswith(self.host_excluded):
            real = self._resolve(path)
            if real is not None and self.relative(real) is not None:
                path, rel = real, self.relative(real)
        if rel is not None:
            if path.startswith(self.excluded) and not rel.startswith("git:"):
                return None
            if rel == ".git" or rel.startswith(".git/"):
                rel = "git:" + rel[5:]
            return "checkout", rel
        if path == "/" or path.startswith(self.host_excluded):
            return None
        if path.startswith("/proc/"):
            head = path[6:].split("/", 1)[0]
            if head in ("self", "thread-self", str(os.getpid())):
                return None
            return "host", "proc"
        for bh in self.bh_homes:
            if path == bh or path.startswith(bh + "/"):
                return "host", "bh-home"
        if path.startswith("/etc/"):
            return "host", "etc"
        if path.startswith("/sys/"):
            return "host", "sys"
        if self.home and (path == self.home or path.startswith(self.home + "/")):
            return "host", "home"
        return "host", "other"


@dataclass(frozen=True)
class Spawn:
    """What a process spawn means for the guard."""

    tool: str  # "git rev-parse", "just", "bh", "python -m beadhive", "script"
    path: str | None = None  # the checkout read it counts as, or None
    host: str | None = None  # a host kind (git-global) instead
    source: str | None = None  # the script or justfile behind a ``**`` read


def _argv(event: str, args: tuple) -> tuple[list[str], str | None, Mapping | None, object]:
    if event == "subprocess.Popen":
        exe, argv, cwd, env = args
    elif event in ("os.posix_spawn", "os.exec"):
        exe, argv, env = args
        cwd = None
    else:  # os.system
        exe, argv, cwd, env = None, args[0], None, None
    if isinstance(argv, (str, bytes)):
        parts = os.fsdecode(argv).split()
    else:
        parts = [
            os.fsdecode(a) if isinstance(a, (bytes, os.PathLike)) else str(a) for a in argv or ()
        ]
    if not parts and exe is not None:
        parts = [os.fsdecode(exe)]
    return parts, _decode(cwd), env if isinstance(env, Mapping) else None, exe


def _unwrap(parts: list[str]) -> list[str]:
    """Strip ``sh -c``, ``env A=B`` and ``uv run [opts]`` wrappers."""
    for _ in range(4):
        if not parts:
            return parts
        a0 = os.path.basename(parts[0])
        if a0 in ("sh", "bash") and len(parts) >= 3 and parts[1] == "-c":
            parts = parts[2].split()
        elif a0 == "env":
            rest = parts[1:]
            while rest and ("=" in rest[0] or rest[0].startswith("-")):
                rest = rest[1:]
            parts = rest
        elif a0 == "uv" and len(parts) >= 2 and parts[1] == "run":
            rest = parts[2:]
            while rest and rest[0].startswith("-"):
                rest = rest[1:]
            parts = rest
        else:
            return parts
    return parts


def _join(base: str, path: str) -> str:
    return os.path.normpath(os.path.join(base, path))


def classify_spawn(
    event: str, args: tuple, checkout: Checkout, *, cwd: str | None = None
) -> Spawn | None:
    """Apply the fail-closed spawn rule to one process audit event."""
    parts, given_cwd, env, _exe = _argv(event, args)
    parts = _unwrap(parts)
    if not parts:
        return None
    base = given_cwd if given_cwd is not None else (cwd if cwd is not None else _getcwd())
    base = _join(cwd or _getcwd(), base)
    a0 = os.path.basename(parts[0])
    if a0 == "git":
        return _classify_git(parts, base, env, checkout)
    in_checkout = checkout.in_checkout(base)
    if a0 == "just":
        justfile = None
        workdir = None
        introspection = False
        i = 1
        # Options precede the first positional (the recipe or its arguments); a flag after it
        # is a recipe argument, not a just option, so it must not downgrade the spawn.
        while i < len(parts):
            a = parts[i]
            if not a.startswith("-") or a == "-":
                break
            if a in ("-f", "--justfile") and i + 1 < len(parts):
                justfile = _join(base, parts[i + 1])
                i += 2
            elif a.startswith("--justfile="):
                justfile = _join(base, a.split("=", 1)[1])
                i += 1
            elif a in ("-d", "--working-directory") and i + 1 < len(parts):
                workdir = _join(base, parts[i + 1])
                i += 2
            elif a.startswith("--working-directory="):
                workdir = _join(base, a.split("=", 1)[1])
                i += 1
            elif a in _JUST_VALUE_OPTIONS and i + 1 < len(parts):
                i += 2
            elif a in _JUST_TWO_VALUE_OPTIONS and i + 2 < len(parts):
                i += 3
            else:
                introspection = introspection or a in _JUST_INTROSPECTION
                i += 1
        if workdir is not None:
            base = workdir
        elif justfile is not None:
            base = os.path.dirname(justfile)  # just runs recipes in the justfile's directory
        if justfile is not None:
            if checkout.in_checkout(justfile):
                target = checkout.relative(justfile)
            elif checkout.in_checkout(base):
                # A justfile outside the checkout still runs its recipes with the checkout as
                # cwd (``-d``), so they can read anything there: fail closed.
                return Spawn("just", "**", source=justfile)
            else:
                return None
        elif checkout.in_checkout(base):
            target = "justfile"
        else:
            return None
        # Introspection parses the justfile and runs nothing; anything else runs recipes or
        # evaluates backtick assignments (``--dry-run`` included), which can read anything.
        if introspection:
            return Spawn("just", target)
        return Spawn("just", "**", source=target)
    if a0 == "bh":
        return Spawn("bh", "**") if in_checkout else None
    if a0 in ("sh", "bash", "zsh"):
        for a in parts[1:]:
            if not a.startswith("-"):
                return _script(_join(base, a), checkout)
        return None
    if a0.startswith("python") or parts[0] == sys.executable:
        i = 1
        while i < len(parts):
            a = parts[i]
            if a == "-m":
                mod = parts[i + 1] if i + 1 < len(parts) else ""
                if mod == "beadhive" or mod.startswith("beadhive."):
                    return Spawn("python -m beadhive", "**") if in_checkout else None
                return None
            if a == "-c":
                return None
            if a in _PYTHON_VALUE_OPTIONS:
                i += 2
                continue
            if a.startswith("-") and a != "-":
                i += 1
                continue
            return _script(_join(base, a), checkout)
        return None
    if "/" in parts[0]:
        return _script(_join(base, parts[0]), checkout)
    return None


def _script(path: str, checkout: Checkout) -> Spawn | None:
    """A repo script reads the whole tree (``**``), whatever its cwd (fail-closed, S3).

    A script that lives in the checkout reaches every file through its own location
    (``$0``, ``__file__``), so its location makes the checkout its target even when its cwd is
    elsewhere; its reads are invisible in-process, like a ``bh`` child's. ``source`` keeps the
    script's path for the report and for the ``tests/fixtures`` exemption.
    """
    rel = checkout.relative(path)
    if rel is None or rel.startswith("git:") or not checkout.in_checkout(path):
        return None
    if not _isfile(path):
        return None
    return Spawn("script", "**", source=rel)


def _classify_git(parts: list[str], base: str, env: Mapping | None, checkout: Checkout) -> Spawn:
    args = parts[1:]
    target = base
    sub = ""
    i = 0
    while i < len(args):
        a = args[i]
        if a in _GIT_VALUE_OPTIONS and i + 1 < len(args):
            if a == "-C":
                target = _join(target, args[i + 1])
            elif a in ("--git-dir", "--work-tree"):
                target = _join(target, args[i + 1])
            i += 2
            continue
        if a.startswith(("--git-dir=", "--work-tree=")):
            target = _join(target, a.split("=", 1)[1])
            i += 1
            continue
        if a.startswith("-"):
            if a == "--version":
                return Spawn("git --version")
            i += 1
            continue
        sub = a
        break
    rest = args[i + 1 :] if sub else []
    tool = f"git {sub}".strip()
    if sub in _GIT_EXEMPT_SUBCOMMANDS:
        return Spawn(tool)
    if "--global" in rest or "--system" in rest:
        return Spawn(tool, host="git-global")
    if env is not None:
        for var in ("GIT_DIR", "GIT_WORK_TREE"):
            if env.get(var):
                target = _join(base, str(env[var]))
                break
    if sub == "config":
        for j, a in enumerate(rest):
            value = None
            if a in ("--file", "-f") and j + 1 < len(rest):
                value = rest[j + 1]
            elif a.startswith("--file="):
                value = a.split("=", 1)[1]
            if value is not None:
                file = _join(base, value)
                if checkout.in_checkout(file):
                    return Spawn(tool, checkout.relative(file))
                return Spawn(tool)
    positional = [a for a in rest if not a.startswith("-")]
    if sub == "init":
        if positional:
            target = _join(target, positional[-1])
    elif sub == "clone":
        source = positional[0] if positional else ""
        src = _join(target, source) if source and "://" not in source else None
        if src is not None and checkout.in_checkout(src):
            return Spawn(tool, "git:" + sub)
        return Spawn(tool)
    if checkout.in_checkout(target):
        return Spawn(tool, "git:" + sub)
    return Spawn(tool)


# --------------------------------------------------------------------------- frames


def _frame_rel(checkout: Checkout, filename: str) -> str | None:
    return checkout.frame_rel(filename)


def _import_frame(frame, checkout: Checkout) -> bool:
    """FP3/FP5: import machinery, a metadata scan or rewriting sits INSIDE the reader.

    The scan walks outwards and stops at the first checkout frame: only machinery innermost of
    it filters the read. A test module's own ``<module>`` code that calls ``open()`` while it is
    imported has ``exec_module`` as its caller, which is outside the checkout frame, so the
    read is still seen.
    """
    n = 0
    while frame is not None and n < _IMPORT_SCAN_DEPTH:
        fn = frame.f_code.co_filename
        if fn.startswith(_IMPORT_FRAMES) or fn.endswith("/pkgutil.py"):
            return True
        if any(part in fn for part in _IMPORT_FRAME_PARTS):
            return True
        if _frame_rel(checkout, fn) is not None:
            return False
        frame = frame.f_back
        n += 1
    return False


def _linecache_frame(frame) -> bool:
    """The open was made by ``linecache`` (directly or through ``tokenize.open``)."""
    n = 0
    while frame is not None and n < 6:
        if frame.f_code.co_filename.endswith("/linecache.py"):
            return True
        frame = frame.f_back
        n += 1
    return False


@dataclass
class Site:
    reader: str  # "path:line" of the innermost checkout frame
    reader_func: str
    via: str  # "path:line" of the nearest tests/ frame (may equal reader)
    module_owner: str | None  # rel path of the nearest checkout <module> frame at/above reader
    #: ``module_owner`` when that ``<module>`` frame is being imported (its caller is import
    #: machinery or assertion rewriting), not run by ``runpy`` / ``exec``.
    importing: str | None = None


def _site(frame, checkout: Checkout) -> Site | None:
    reader = None
    func = ""
    via = None
    owner = None
    importing = None
    n = 0
    while frame is not None and n < 120:
        rel = _frame_rel(checkout, frame.f_code.co_filename)
        if rel is not None:
            loc = f"{rel}:{frame.f_lineno}"
            if reader is None:
                reader, func = loc, frame.f_code.co_name
            if via is None and rel.startswith("tests/"):
                via = loc
            if owner is None and frame.f_code.co_name == "<module>":
                owner = rel
                if _import_caller(frame.f_back):
                    importing = rel
            if via is not None and owner is not None:
                break
        frame = frame.f_back
        n += 1
    if reader is None:
        return None
    return Site(reader, func, via or reader, owner, importing)


def _import_caller(frame) -> bool:
    if frame is None:
        return False
    fn = frame.f_code.co_filename
    return fn.startswith(_IMPORT_FRAMES) or "_pytest/assertion/rewrite" in fn


def reader_kind(site: str) -> str:
    path = site.rsplit(":", 1)[0]
    if path.startswith(("tests/harness/", "tests/stateful_fixtures")) or path.endswith(
        "conftest.py"
    ):
        return "harness"
    if path.startswith("tests/"):
        return "test"
    if path.startswith(("src/", "packages/")):
        return "product"
    if path.startswith("scripts/"):
        return "scripts"
    return "other"


# --------------------------------------------------------------------------- import closure


class ImportClosure:
    """Static import closure of a test module, followed through checkout modules only."""

    def __init__(self, checkout: Checkout) -> None:
        self.checkout = checkout
        self._edges: dict[str, frozenset[str]] = {}
        self._closures: dict[str, frozenset[str]] = {}

    def _roots(self) -> list[str]:
        out = []
        for entry in sys.path:
            if not entry:
                entry = _getcwd()
            p = os.path.normpath(_abspath(entry))
            rel = _frame_rel(self.checkout, p + "/x")
            if rel is not None:
                out.append(p)
        return list(dict.fromkeys(out))

    def _resolve(self, dotted: str, roots: list[str]) -> list[str]:
        parts = dotted.split(".")
        found = []
        for root in roots:
            base = os.path.join(root, *parts)
            for cand in (base + ".py", os.path.join(base, "__init__.py")):
                if _isfile(cand):
                    found.append(os.path.normpath(cand))
            if found:
                for k in range(1, len(parts)):
                    init = os.path.join(root, *parts[:k], "__init__.py")
                    if _isfile(init):
                        found.append(os.path.normpath(init))
                break
        return found

    def _imports(self, path: str, roots: list[str]) -> frozenset[str]:
        cached = self._edges.get(path)
        if cached is not None:
            return cached
        out: set[str] = set()
        try:
            with _open(path, "rb") as fh:
                tree = ast.parse(fh.read(), filename=path)
        except (OSError, SyntaxError, ValueError):
            self._edges[path] = frozenset()
            return self._edges[path]
        here = os.path.dirname(path)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    out.update(self._resolve(alias.name, roots))
            elif isinstance(node, ast.ImportFrom):
                if node.level:
                    base = here
                    for _ in range(node.level - 1):
                        base = os.path.dirname(base)
                    mod = (node.module or "").split(".") if node.module else []
                    stem = os.path.join(base, *mod)
                    for cand in (stem + ".py", os.path.join(stem, "__init__.py")):
                        if _isfile(cand):
                            out.add(os.path.normpath(cand))
                    for alias in node.names:
                        for cand in (
                            os.path.join(stem, alias.name + ".py"),
                            os.path.join(stem, alias.name, "__init__.py"),
                        ):
                            if _isfile(cand):
                                out.add(os.path.normpath(cand))
                elif node.module:
                    out.update(self._resolve(node.module, roots))
                    for alias in node.names:
                        out.update(self._resolve(f"{node.module}.{alias.name}", roots))
        self._edges[path] = frozenset(out)
        return self._edges[path]

    def closure(self, module_path: str) -> frozenset[str]:
        module_path = os.path.normpath(module_path)
        cached = self._closures.get(module_path)
        if cached is not None:
            return cached
        roots = self._roots()
        seen = {module_path}
        todo = [module_path]
        while todo:
            for dep in self._imports(todo.pop(), roots):
                if dep not in seen:
                    seen.add(dep)
                    todo.append(dep)
        result = frozenset(seen | {_realpath(p) for p in seen})
        self._closures[module_path] = result
        return result


# --------------------------------------------------------------------------- recording


@dataclass
class Bucket:
    """Reads recorded for one test, one module import, one fixture or the session."""

    globs: tuple[str, ...] | None = None
    host_kinds: frozenset[str] = frozenset()
    violations: dict[str, dict] = field(default_factory=dict)
    covered: dict[str, dict] = field(default_factory=dict)
    host: dict[str, dict] = field(default_factory=dict)
    more: int = 0

    def add(self, read: dict) -> None:
        path = read["path"]
        if self.globs is not None and covers(self.globs, path):
            target = self.covered
        else:
            target = self.violations
        if path in target:
            return
        if len(target) >= MAX_PATHS:
            self.more += 1
            return
        target[path] = read

    def add_host(self, read: dict) -> None:
        key = read["path"]
        if key not in self.host and len(self.host) < MAX_PATHS:
            self.host[key] = read

    def saw_checkout(self) -> bool:
        return bool(self.violations or self.covered)


def _read(path: str, site: Site, phase: str | None, fixture: str | None, spawn: str | None):
    read = {
        "path": path,
        "site": site.reader,
        "via": site.via,
        "reader": reader_kind(site.reader),
        "phase": phase,
    }
    if fixture:
        read["fixture"] = fixture
    if spawn:
        read["spawn"] = spawn
    return read


def _describe(read: dict) -> str:
    where = read["site"]
    if read.get("via") and read["via"] != where:
        where = f"{where} via {read['via']}"
    if read.get("fixture"):
        where = f"fixture {read['fixture']}, {where}"
    if read.get("spawn"):
        where = f"{read['spawn']} started in the checkout, {where}"
    return f"{read['path']} ({where})"


def _first(reads: Sequence[dict], limit: int = 3) -> str:
    shown = ", ".join(_describe(r) for r in reads[:limit])
    if len(reads) > limit:
        shown += f" and {len(reads) - limit} more"
    return shown


def render_failure(nodeid: str, reads: Sequence[dict], globs: Sequence[str] | None) -> str:
    """The S2 teardown failure message."""
    if globs is None:
        return (
            f"data-read guard: {nodeid} read {_first(reads)} without @pytest.mark.reads_repo; "
            "declare the paths or stop reading the checkout"
        )
    return (
        f"data-read guard: {nodeid} read {_first(reads)} outside declared paths {list(globs)}; "
        "widen @pytest.mark.reads_repo(paths=...) or stop reading the checkout"
    )


def render_import_failure(module: str, reads: Sequence[dict], globs: Sequence[str] | None) -> str:
    """The S2 collection failure message for an import-time read."""
    if globs is None:
        return (
            f"data-read guard: {module} read {_first(reads)} at import without a module "
            "pytestmark = pytest.mark.reads_repo(paths=[...]); declare the paths or stop "
            "reading the checkout"
        )
    return (
        f"data-read guard: {module} read {_first(reads)} at import outside declared paths "
        f"{list(globs)}; widen the module pytestmark or stop reading the checkout"
    )


class _ItemState:
    def __init__(self, item: pytest.Item, module_abs: str, bucket: Bucket) -> None:
        self.item = item
        self.module_abs = module_abs
        self.bucket = bucket


class Guard:
    """Per-process recorder (workers) and report merger (controller / single process)."""

    def __init__(self, config: pytest.Config, mode: str, *, records: bool) -> None:
        self.config = config
        self.mode = mode
        self.records = records
        self.merges = getattr(config, "workerinput", None) is None
        rootpath = Path(str(config.rootpath))
        basetemp = getattr(config.option, "basetemp", None)
        self.checkout = Checkout.discover(rootpath, basetemp=str(basetemp) if basetemp else None)
        self.closure = ImportClosure(self.checkout)
        self._busy: set[int] = set()
        self.phase: str | None = None
        self.current: _ItemState | None = None
        self.collecting: tuple[str, str] | None = None  # (abs path, rel path)
        self.fixture_stack: list[Any] = []
        self.fixture_reads: dict[int, tuple[str, Bucket]] = {}
        self.module_reads: dict[str, Bucket] = {}
        self.session = Bucket()
        self._shipped_modules: set[str] = set()
        self._shipped_fixtures: set[int] = set()
        self._shipped_session: set[str] = set()
        self.merged = _Merged()
        self.report_written: str | None = None

    # ----- the audit hook -----------------------------------------------------------------

    def on_event(self, event: str, args: tuple, frame) -> None:
        tid = threading.get_ident()
        if tid in self._busy:
            return
        self._busy.add(tid)
        try:
            if event in _PROC_EVENTS:
                self._on_spawn(event, args, frame)
            else:
                self._on_path(event, args, frame)
        except Exception:  # noqa: BLE001 - an audit hook must never break the audited call
            pass
        finally:
            self._busy.discard(tid)

    def _on_path(self, event: str, args: tuple, frame) -> None:
        listing = False
        if event == "open":
            path, mode, flags = args
            if isinstance(path, int):
                return
            raw = _decode(path)
            if raw is None:
                return
            if mode is None:
                if not raw.startswith("/"):
                    return  # FP1: dir_fd-relative os.open, unresolvable
                if (flags or 0) & os.O_ACCMODE == os.O_WRONLY:
                    return
            elif not ("r" in str(mode) or "+" in str(mode)):
                return
        elif event == "glob.glob/2":
            raw = _decode(args[2]) or _decode(args[0])
            listing = True
        elif event == "glob.glob":
            raw = _decode(args[0])
            listing = True
        elif event == "sqlite3.connect":
            raw = sqlite_database_path(_decode(args[0]))
        else:  # os.listdir / os.scandir: None means the cwd, an int is an fd
            target = args[0] if args else None
            if isinstance(target, int):
                return
            raw = "." if target is None else _decode(target)
            listing = True
        if raw is None or raw == ":memory:":
            return
        path = os.path.normpath(raw if raw.startswith("/") else os.path.join(_getcwd(), raw))
        kind = self.checkout.classify(path)
        if kind is None:
            return
        category, detail = kind
        if category == "checkout":
            if detail.startswith("tests/fixtures/") or detail == "tests/fixtures":
                return
            if _import_frame(frame, self.checkout):
                return
            if listing and self._is_sys_path(path):
                return  # FP3: a sys.path scan, whoever called it
            site = _site(frame, self.checkout)
            if site is None:
                return
            file = site.reader.rsplit(":", 1)[0]
            if (file, site.reader_func) in NOISE_SITES:
                return  # FP8
            if reader_kind(site.reader) == "product" and _resource(detail):
                return  # FP6
            if detail.endswith(".py") and _linecache_frame(frame) and self._in_closure(path):
                return
            self._record(_read(detail, site, self.phase, self._fixture_key(), None), site)
        else:
            if not listing and not _exists(path):
                return  # FP4
            if _import_frame(frame, self.checkout):
                return
            site = _site(frame, self.checkout)
            if site is None:
                return
            self._record_host(detail, path, site)

    def _on_spawn(self, event: str, args: tuple, frame) -> None:
        spawn = classify_spawn(event, args, self.checkout)
        if spawn is None or (spawn.path is None and spawn.host is None):
            return
        site = _site(frame, self.checkout)
        if site is None:
            return
        if spawn.host is not None:
            self._record_host(spawn.host, spawn.tool, site)
            return
        assert spawn.path is not None
        if (spawn.source or spawn.path).startswith("tests/fixtures/"):
            return  # a fixture script, exempt like a fixture read
        tool = f"{spawn.tool} {spawn.source}" if spawn.source else spawn.tool
        self._record(_read(spawn.path, site, self.phase, self._fixture_key(), tool), site)

    def _is_sys_path(self, path: str) -> bool:
        for entry in sys.path:
            if os.path.normpath(_abspath(entry or ".")) == path:
                return True
        return False

    def _in_closure(self, path: str) -> bool:
        module = None
        if self.current is not None:
            module = self.current.module_abs
        elif self.collecting is not None:
            module = self.collecting[0]
        if module is None:
            return False
        closure = self.closure.closure(module)
        return path in closure or _realpath(path) in closure

    def _fixture_key(self) -> str | None:
        if not self.fixture_stack:
            return None
        fixturedef = self.fixture_stack[-1]
        return f"{fixturedef.argname}@{fixturedef.scope}"

    def _record(self, read: dict, site: Site) -> None:
        if site.importing is not None:
            # An import-time read belongs to the module being imported, whichever test (or
            # collection) happened to import it first on this worker: order-independent.
            bucket = self.module_reads.get(site.importing)
            if bucket is None:
                bucket = self.module_reads[site.importing] = Bucket()
            bucket.add(dict(read, phase="import"))
            return
        if self.current is not None:
            self.current.bucket.add(read)
            if self.fixture_stack:
                fixturedef = self.fixture_stack[-1]
                key = id(fixturedef)
                if key not in self.fixture_reads:
                    self.fixture_reads[key] = (self._fixture_key() or "?", Bucket())
                self.fixture_reads[key][1].add(read)
            return
        self.session.add(dict(read, phase=read.get("phase") or "session"))

    def _record_host(self, kind: str, path: str, site: Site) -> None:
        if self.current is None:
            return
        if kind in self.current.bucket.host_kinds:
            return
        self.current.bucket.add_host(
            {"path": path, "kind": kind, "site": site.reader, "reader": reader_kind(site.reader)}
        )

    # ----- pytest hooks (recording side) --------------------------------------------------

    @pytest.hookimpl(wrapper=True)
    def pytest_make_collect_report(self, collector: pytest.Collector):
        if not self.records or not isinstance(collector, pytest.Module):
            return (yield)
        abs_path = os.path.normpath(str(collector.path))
        rel = _frame_rel(self.checkout, abs_path)
        if rel is None:
            return (yield)
        self.collecting = (abs_path, rel)
        try:
            report = yield
        finally:
            self.collecting = None
        bucket = self.module_reads.get(rel)
        if bucket is None or not bucket.violations and not bucket.covered:
            return report
        globs = None
        with contextlib.suppress(Exception):
            marks = getattr(collector.obj, "pytestmark", [])
            globs = marker_globs(marks if isinstance(marks, list) else [marks])
        if globs is not None:
            # The module marker was only known after the import; re-sort the bucket.
            reads = list(bucket.violations.values()) + list(bucket.covered.values())
            bucket.globs, bucket.violations, bucket.covered = globs, {}, {}
            for read in reads:
                bucket.add(read)
        else:
            bucket.globs = None
        if self.mode == "enforce" and bucket.violations and report.passed:
            message = render_import_failure(rel, list(bucket.violations.values()), globs)
            return pytest.CollectReport(collector.nodeid, "failed", message, [])
        return report

    @pytest.hookimpl(wrapper=True)
    def pytest_runtest_protocol(self, item: pytest.Item, nextitem):
        markers = list(item.iter_markers())
        bucket = Bucket(globs=marker_globs(markers), host_kinds=marker_host_kinds(markers))
        self.current = _ItemState(item, os.path.normpath(str(item.path)), bucket)
        try:
            return (yield)
        finally:
            self.current = None
            self.phase = None

    @pytest.hookimpl(wrapper=True)
    def pytest_runtest_setup(self, item):
        linecache.clearcache()  # FN5: the first source read of every test reaches the hook
        return (yield from self._phase("setup"))

    @pytest.hookimpl(wrapper=True)
    def pytest_runtest_call(self, item):
        return (yield from self._phase("call"))

    @pytest.hookimpl(wrapper=True)
    def pytest_runtest_teardown(self, item, nextitem):
        return (yield from self._phase("teardown"))

    def _phase(self, name: str):
        self.phase = name
        try:
            return (yield)
        finally:
            self.phase = None

    @pytest.hookimpl(wrapper=True)
    def pytest_fixture_setup(self, fixturedef, request):
        self.fixture_stack.append(fixturedef)
        try:
            return (yield)
        finally:
            self.fixture_stack.pop()

    @pytest.hookimpl(wrapper=True)
    def pytest_runtest_makereport(self, item: pytest.Item, call):
        report = yield
        state = self.current
        if report.when != "teardown" or state is None or state.item is not item:
            return report
        bucket = state.bucket
        try:
            self._apply_closure(item, bucket)
            payload = self._payload(item, bucket)
        except Exception as exc:  # noqa: BLE001 - recording must never fail a test (N3)
            payload = {"module": item.nodeid.split("::", 1)[0], "error": repr(exc)[:500]}
        setattr(report, REPORT_ATTR, payload)
        if self.mode == "enforce" and bucket.violations and report.passed:
            report.outcome = "failed"
            report.longrepr = render_failure(
                item.nodeid, list(bucket.violations.values()), bucket.globs
            )
        return report

    def _apply_closure(self, item: pytest.Item, bucket: Bucket) -> None:
        info = getattr(item, "_fixtureinfo", None)
        if info is None or not self.fixture_reads:
            return
        for defs in info.name2fixturedefs.values():
            if not defs:
                continue
            fixturedef = defs[-1]
            if fixturedef.scope == "function":
                continue
            entry = self.fixture_reads.get(id(fixturedef))
            if entry is None:
                continue
            key, reads = entry
            for read in list(reads.violations.values()) + list(reads.covered.values()):
                bucket.add(dict(read, fixture=key, phase="closure"))

    def _payload(self, item: pytest.Item, bucket: Bucket) -> dict:
        payload: dict[str, Any] = {
            "module": item.nodeid.split("::", 1)[0],
            "marked": bucket.globs is not None,
        }
        if bucket.globs is not None:
            payload["globs"] = list(bucket.globs)
        if bucket.violations:
            payload["violations"] = list(bucket.violations.values())
        if bucket.covered:
            payload["covered"] = len(bucket.covered)
        if bucket.more:
            payload["more"] = bucket.more
        if bucket.host:
            payload["host"] = list(bucket.host.values())
        imports = {
            module: _bucket_json(b)
            for module, b in self.module_reads.items()
            if module not in self._shipped_modules and (b.violations or b.covered)
        }
        if imports:
            payload["imports"] = imports
            self._shipped_modules.update(imports)
        fixtures = {}
        for key, (name, b) in self.fixture_reads.items():
            if key not in self._shipped_fixtures and b.saw_checkout():
                fixtures[name] = [*b.violations.values(), *b.covered.values()]
                self._shipped_fixtures.add(key)
        if fixtures:
            payload["fixtures"] = fixtures
        session = [r for p, r in self.session.violations.items() if p not in self._shipped_session]
        if session:
            payload["session"] = session
            self._shipped_session.update(r["path"] for r in session)
        return payload

    # ----- merging side (controller or single process) -----------------------------------

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        if not self.merges or report.when != "teardown":
            return
        payload = getattr(report, REPORT_ATTR, None)
        if isinstance(payload, dict):
            self.merged.add(report.nodeid, payload)

    def pytest_sessionfinish(self, session: pytest.Session, exitstatus) -> None:
        if not self.merges:
            return
        target = report_path()
        if target is None:
            return
        data = self.merged.render(self.mode, str(self.config.rootpath))
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_name(target.name + ".tmp")
            tmp.write_text(json.dumps(data, indent=1, sort_keys=True) + "\n", encoding="utf-8")
            os.replace(tmp, target)
            self.report_written = str(target)
        except OSError as exc:
            self.report_written = f"not written: {exc}"

    def pytest_terminal_summary(self, terminalreporter, exitstatus, config) -> None:
        if not self.merges:
            return
        for line in self.merged.summary_lines(self.mode, self.report_written):
            terminalreporter.write_line(line)


def _test_module(rel: str) -> bool:
    """A test module (not harness, conftest or product): the one place a module mark helps."""
    return reader_kind(f"{rel}:0") == "test"


def _resource(rel: str) -> bool:
    return bool(_RESOURCE_RE.match(rel)) and not rel.endswith(".py")


def _bucket_json(bucket: Bucket) -> dict:
    out: dict[str, Any] = {"marked": bucket.globs is not None}
    if bucket.globs is not None:
        out["globs"] = list(bucket.globs)
    if bucket.violations:
        out["violations"] = list(bucket.violations.values())
    if bucket.covered:
        out["covered"] = len(bucket.covered)
    return out


class _Merged:
    """The run-wide report, merged from every worker's teardown payloads."""

    def __init__(self) -> None:
        self.tests_seen = 0
        self.tests: dict[str, dict] = {}
        self.imports: dict[str, dict] = {}
        self.fixtures: dict[str, list] = {}
        self.session: dict[str, dict] = {}
        self.marked_without_read: list[str] = []
        self.errors: dict[str, str] = {}

    def add(self, nodeid: str, payload: dict) -> None:
        self.tests_seen += 1
        if payload.get("error"):
            self.errors[nodeid] = str(payload["error"])
            return
        entry = {
            k: payload[k]
            for k in ("module", "marked", "globs", "violations", "more", "host")
            if k in payload
        }
        if payload.get("violations") or payload.get("host"):
            self.tests[nodeid] = entry
        elif payload.get("marked") and not payload.get("covered"):
            self.marked_without_read.append(nodeid)
        for module, data in (payload.get("imports") or {}).items():
            self.imports.setdefault(module, data)
        for name, reads in (payload.get("fixtures") or {}).items():
            known = self.fixtures.setdefault(name, [])
            seen = {r["path"] for r in known}
            known.extend(r for r in reads if r["path"] not in seen and len(known) < MAX_PATHS)
        for read in payload.get("session") or ():
            self.session.setdefault(read["path"], read)

    def _counts(self) -> dict[str, Any]:
        unmarked = {n: t for n, t in self.tests.items() if t.get("violations") and not t["marked"]}
        outside = {n: t for n, t in self.tests.items() if t.get("violations") and t["marked"]}
        host = {n: t for n, t in self.tests.items() if t.get("host")}
        by_reader: dict[str, int] = {}
        spawn_only = 0
        for t in unmarked.values():
            kinds = {
                f"{r['reader']}:{r['spawn'].split()[0]}" if r.get("spawn") else r["reader"]
                for r in t["violations"]
            }
            for k in kinds:
                by_reader[k] = by_reader.get(k, 0) + 1
            if all(r.get("spawn") for r in t["violations"]):
                spawn_only += 1
        tests_imports = {m: d for m, d in self.imports.items() if _test_module(m)}
        imports_unmarked = [m for m, d in tests_imports.items() if d.get("violations")]
        return {
            "tests_run": self.tests_seen,
            "unmarked_checkout_readers": len(unmarked),
            "unmarked_checkout_modules": len({t["module"] for t in unmarked.values()}),
            "unmarked_by_reader": dict(sorted(by_reader.items())),
            "unmarked_spawn_only": spawn_only,
            "out_of_glob_tests": len(outside),
            "out_of_glob_modules": len({t["module"] for t in outside.values()}),
            "import_time_modules": len(tests_imports),
            "import_time_violation_modules": len(imports_unmarked),
            "import_time_other_modules": len(self.imports) - len(tests_imports),
            "unmarked_host_readers": len(host),
            "marked_without_read": len(self.marked_without_read),
            "fixtures_that_read": len(self.fixtures),
            "guard_errors": len(self.errors),
        }

    def _modules(self) -> dict[str, dict]:
        modules: dict[str, dict] = {}
        for _nodeid, t in sorted(self.tests.items()):
            if not t.get("violations"):
                continue
            m = modules.setdefault(
                t["module"], {"unmarked_tests": 0, "out_of_glob_tests": 0, "paths": [], "sites": []}
            )
            m["out_of_glob_tests" if t["marked"] else "unmarked_tests"] += 1
            for r in t["violations"]:
                if r["path"] not in m["paths"] and len(m["paths"]) < MAX_PATHS:
                    m["paths"].append(r["path"])
                if r["site"] not in m["sites"] and len(m["sites"]) < MAX_PATHS:
                    m["sites"].append(r["site"])
        for module, d in self.imports.items():
            if d.get("violations") and _test_module(module):
                m = modules.setdefault(
                    module,
                    {"unmarked_tests": 0, "out_of_glob_tests": 0, "paths": [], "sites": []},
                )
                m["import_time"] = True
        return dict(sorted(modules.items()))

    def render(self, mode: str, root: str) -> dict:
        return {
            "schema": SCHEMA,
            "mode": mode,
            "root": root,
            "summary": self._counts(),
            "modules": self._modules(),
            "tests": dict(sorted(self.tests.items())),
            "import_time": dict(sorted(self.imports.items())),
            "fixtures": dict(sorted(self.fixtures.items())),
            "session": sorted(self.session.values(), key=lambda r: r["path"]),
            "marked_without_read": sorted(self.marked_without_read),
            "errors": dict(sorted(self.errors.items())),
        }

    def summary_lines(self, mode: str, written: str | None) -> list[str]:
        c = self._counts()
        lines = [
            f"data-read guard ({mode}): {c['tests_run']} tests checked",
            f"  unmarked checkout readers: {c['unmarked_checkout_readers']} tests in "
            f"{c['unmarked_checkout_modules']} modules (by reader: {c['unmarked_by_reader']}; "
            f"spawn only: {c['unmarked_spawn_only']})",
            f"  out-of-glob reads: {c['out_of_glob_tests']} tests in "
            f"{c['out_of_glob_modules']} modules",
            f"  import-time checkout reads: {c['import_time_modules']} test modules "
            f"({c['import_time_violation_modules']} undeclared), "
            f"{c['import_time_other_modules']} other modules",
            f"  warnings: {c['unmarked_host_readers']} tests read the host undeclared, "
            f"{c['marked_without_read']} marked tests read nothing",
        ]
        if c["guard_errors"]:
            lines.append(f"  guard errors (recording only, no test failed): {c['guard_errors']}")
        modules = self._modules()
        top = sorted(modules.items(), key=lambda kv: -(kv[1]["unmarked_tests"]))[:10]
        for module, m in top:
            lines.append(
                f"    {module}: {m['unmarked_tests']} unmarked, {m['out_of_glob_tests']} "
                f"out of glob; e.g. {', '.join(m['paths'][:3])}"
            )
        if written:
            lines.append(f"  report: {written}")
        return lines


# --------------------------------------------------------------------------- wiring

_ACTIVE: Guard | None = None
_HOOK_INSTALLED = False
_MODE: str | None = None


def hook_installed() -> bool:
    """True once this process installed the audit hook (it can never be removed)."""
    return _HOOK_INSTALLED


def mode_from_env(environ: Mapping[str, str] = os.environ) -> str:
    raw = (environ.get(MODE_ENV) or "off").strip().lower()
    if raw not in MODES:
        raise pytest.UsageError(f"{MODE_ENV}={raw!r}: expected one of {', '.join(MODES)}")
    return raw


def report_path(environ: Mapping[str, str] = os.environ) -> Path | None:
    if environ.get(REPORT_ENV):
        return Path(environ[REPORT_ENV])
    if environ.get(REPORT_DIR_ENV) and os.path.isdir(environ[REPORT_DIR_ENV]):
        return Path(environ[REPORT_DIR_ENV]) / REPORT_NAME
    return None


def _dispatch(event: str, args: tuple) -> None:
    if event not in _HANDLED:
        return
    guard = _ACTIVE
    if guard is None or not guard.records:
        return
    try:
        frame = sys._getframe(1)
    except (ValueError, AttributeError):  # N2: no caller frame, or a patched sys._getframe
        frame = None
    guard.on_event(event, args, frame)


def _is_controller(config: pytest.Config) -> bool:
    if getattr(config, "workerinput", None) is not None:
        return False
    return bool(getattr(config.option, "numprocesses", None)) and (
        getattr(config.option, "dist", "no") != "no"
    )


@pytest.hookimpl(trylast=True)
def pytest_configure(config: pytest.Config) -> None:
    global _ACTIVE, _HOOK_INSTALLED, _MODE
    if _MODE is None:
        _MODE = mode_from_env()
    if _MODE == "off":
        return
    if _ACTIVE is not None:
        # A nested in-process session (``pytester.inline_run`` over this repo's conftest): the
        # outer session's guard keeps recording, attributing the nested reads to its own test.
        return
    records = not _is_controller(config)
    guard = Guard(config, _MODE, records=records)
    config.pluginmanager.register(guard, "data-read-guard")
    if records:
        _ACTIVE = guard
        if not _HOOK_INSTALLED:
            sys.addaudithook(_dispatch)
            _HOOK_INSTALLED = True


def pytest_unconfigure(config: pytest.Config) -> None:
    global _ACTIVE
    guard = config.pluginmanager.get_plugin("data-read-guard")
    if guard is not None and _ACTIVE is guard:
        _ACTIVE = None


def _fixture_globs(fixturedef) -> tuple[str, ...] | None:
    func = getattr(fixturedef, "func", None)
    for candidate in (func, getattr(func, "__wrapped__", None)):
        globs = getattr(candidate, _FIXTURE_ATTR, None)
        if globs is not None:
            return globs
    return None


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Apply each ``@reads_repo_fixture`` declaration to every item in its fixture closure."""
    if not _DECORATED:
        return
    for item in items:
        info = getattr(item, "_fixtureinfo", None)
        if info is None:
            continue
        for defs in info.name2fixturedefs.values():
            for fixturedef in defs[-1:]:
                globs = _fixture_globs(fixturedef)
                if globs is not None:
                    item.add_marker(pytest.mark.reads_repo(paths=list(globs)))
