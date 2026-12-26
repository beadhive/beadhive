"""Remember across processes that exact configuration bytes passed validation (bh-kynhns).

Every ``bh`` process validated the same committed documents again, about two thirds of a
configuration read.  Inside :func:`remembering`, which only the ordinary effective read on a
``trusted`` host enters, a check that passed is recorded by the digest of exactly what it
checked, and the next process skips it for the same input.

* Only the expensive pure checks consult this.  Reads, hashes, the publication witness, the
  restore floor, the partition and cross-document checks and the fleet-only HOST override
  guard run on every read.
* Only a pass is stored, never a failure, and nothing but SHA-256 digests and source names.
* An entry counts only while the code that validated it is unchanged: the caller's identity
  (which names the file) and the content of every ``beadhive`` module loaded when it was
  recorded, the validators and their schemas among them.
* A process neither uses nor records a pass once one of those files, or the installed
  distributions, changed after it started: the code it runs may no longer be the code on disk.
* Every loaded ``beadhive`` module must still resolve into the folder the package was loaded
  from, and a record must name at least one source. A switched install link fails that.
* A check that warned is not recorded, so the warning is given again.
* The entry is an owner-only file in an owner-only directory.  Anything else, including a
  damaged, oversized or unwritable one, means full validation, never an error.
"""

from __future__ import annotations

import contextlib
import contextvars
import hashlib
import json
import os
import re
import stat
import sys
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path

from ..domain.ports import ordered_documents_digest

SCHEMA = 1
DIRECTORY = "hq-config-verdicts"
#: Passes kept per kind of check, and the largest entry that is parsed.
MAX_KEYS = 8
MAX_BYTES = 64 * 1024

#: ``~name`` expands through the password database, which no key here covers. The tilde may be
#: written as a YAML or TOML escape, and a user name may begin with digits.
_OTHER_USER = re.compile(r"(?:~|\\(?:x7[eE]|u007[eE]|U0000007[eE]))[0-9]*[A-Za-z_]")
#: File times come from a coarser clock than ``time.time_ns``.
_CLOCK_SLACK_NS = 100_000_000


class _Uncacheable(Exception):
    pass


class _Entry:
    def __init__(
        self,
        path: Path,
        identity: str,
        read: Callable,
        write: Callable,
        *,
        started_ns: int,
        installed: Path,
        package: Path,
        warnings: Callable[[], int],
    ):
        self.package = package
        self.path, self.identity, self.read, self.write = path, identity, read, write
        self.started_ns, self.installed, self.warnings = started_ns, installed, warnings
        #: ``warnings()`` as it was when each check that is about to run was asked for.
        self.asked: dict[tuple[str, str], int] = {}
        self._seen: dict | None = None

    def running_digest(self, sources: list[str]) -> str:
        """:func:`_source_digest`; raises when this process may be running other code."""
        if not sources:
            raise ValueError("no source is named")
        _loaded_sources(self.package)  # raises once a module resolves outside the package
        digest = _source_digest(self.package, sources)
        # Looked at after the content was read, so a replacement during the read shows.
        for path in (*(self.package / name for name in sources), self.installed):
            if _changed_ns(path) >= self.started_ns - _CLOCK_SLACK_NS:
                raise ValueError("changed since this process started")
        return digest

    def seen(self) -> dict:
        """``{"sources": [...], "passed": {kind: [key, ...]}}``, read once per context."""
        if self._seen is None:
            self._seen = self.load()
        return self._seen

    def load(self) -> dict:
        nothing: dict = {"sources": [], "passed": {}}
        try:
            info = os.lstat(self.path.parent)
            if not stat.S_ISDIR(info.st_mode) or info.st_mode & 0o077 or info.st_uid != os.getuid():
                return nothing
            raw = self.read(self.path)
            if raw is None or len(raw) > MAX_BYTES:
                return nothing
            entry = json.loads(raw)
            sources, passed = entry["sources"], entry["passed"]
            if (
                entry["schema"] != SCHEMA
                or entry["identity"] != self.identity
                or entry["sources_sha256"] != self.running_digest(sources)
                or not all(isinstance(keys, list) for keys in passed.values())
            ):
                return nothing
            return {"sources": sources, "passed": dict(passed)}
        except Exception:  # noqa: BLE001 - any doubt is a full validation
            return nothing


_active: contextvars.ContextVar[_Entry | None] = contextvars.ContextVar(
    "hq_config_verdicts", default=None
)


@contextlib.contextmanager
def remembering(
    directory: Path,
    identity: str,
    *,
    read: Callable,
    write: Callable,
    started_ns: int,
    installed: Path,
    package: Path,
    warnings: Callable[[], int],
) -> Iterator[None]:
    """Let the checks run inside this block reuse and record passes.

    ``identity`` names everything outside the checked input and the loaded source that a verdict
    depends on.  ``read(path)`` returns an owner-only file's bytes or ``None``; ``write(path,
    entry)`` replaces it atomically and never raises.

    ``started_ns`` is when this process began to load the package, ``package`` the resolved
    folder it was loaded from then, ``installed`` the directory of its installed
    distributions, and ``warnings()`` counts the warnings validators gave."""
    entry = _Entry(
        directory / f"{identity[:32]}.json",
        identity,
        read,
        write,
        started_ns=started_ns,
        installed=installed,
        package=package,
        warnings=warnings,
    )
    token = _active.set(entry)
    try:
        yield
    finally:
        _active.reset(token)


def _module_files() -> list[str]:
    """Where each loaded ``beadhive`` module was imported from, as imported: links unresolved."""
    return [
        origin
        for name, module in list(sys.modules.items())
        if name.partition(".")[0] == "beadhive" and (origin := getattr(module, "__file__", None))
    ]


def _loaded_sources(package: Path) -> list[str]:
    """The loaded modules' names under ``package``; raises if one now resolves outside it."""
    # Strings, not Path objects: this runs over every loaded module on every read.
    prefix = str(package) + os.sep
    folders: dict[str, str] = {}  # resolved once a folder, not once a module
    names = set()
    for origin in _module_files():
        folder, name = os.path.split(origin)
        resolved = folders.get(folder)
        if resolved is None:
            resolved = folders[folder] = os.path.realpath(folder) + os.sep
        if not resolved.startswith(prefix):
            raise ValueError("a loaded module lies outside the package")
        names.add((resolved[len(prefix) :] + name).replace(os.sep, "/"))
    return sorted(names)


def _source_digest(package: Path, sources: list[str]) -> str:
    """The content of these package sources; raises for anything it cannot read."""
    digest = hashlib.sha256()
    for name in sources:
        if not name.endswith(".py") or ".." in name.split("/") or name.startswith("/"):
            raise ValueError("not a package source")
        data = (package / name).read_bytes()
        digest.update(f"{name}\0{len(data)}\0".encode())
        digest.update(data)
    return digest.hexdigest()


def _changed_ns(path: Path) -> int:
    """When the file or directory last changed; ctime too, as installers preserve mtime."""
    info = os.stat(path)
    return max(info.st_mtime_ns, info.st_ctime_ns)


def documents_key(documents) -> str | None:
    """The exact ordered ``(path, content)`` pairs, or ``None``: do not remember."""
    if _active.get() is None:
        return None
    try:
        if any(_OTHER_USER.search(document.content) for document in documents):
            return None
        return ordered_documents_digest(documents)
    except (AttributeError, TypeError, UnicodeError):
        return None


def _encode(node):
    if node is None:
        return None
    kind = type(node).__name__
    if isinstance(node, str):
        if _OTHER_USER.search(node):
            raise _Uncacheable
        return [kind, str(node)]
    if isinstance(node, int):
        return [kind, int(node)]
    if isinstance(node, float):
        return [kind, repr(float(node))]
    if isinstance(node, Mapping):
        return ["map", [[_encode(key), _encode(value)] for key, value in node.items()]]
    if isinstance(node, (list, tuple)):
        return ["list", [_encode(item) for item in node]]
    raise _Uncacheable


def mapping_key(scope: str, document) -> str | None:
    """Exactly what the settings validator is handed, types included, or ``None``."""
    if _active.get() is None:
        return None
    try:
        text = json.dumps([scope, _encode(document)])
    except (_Uncacheable, RecursionError, ValueError, TypeError):
        return None
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def passed(kind: str, key: str | None) -> bool:
    entry = _active.get()
    if entry is None or key is None:
        return False
    if key in entry.seen()["passed"].get(kind, ()):
        return True
    entry.asked[kind, key] = entry.warnings()
    return False


def record(kind: str, key: str | None) -> None:
    """Record a pass.  Best effort: a lost or refused write costs one validation."""
    entry = _active.get()
    if entry is None or key is None:
        return
    with contextlib.suppress(Exception):
        if entry.warnings() != entry.asked.get((kind, key), entry.warnings()):
            return
        current = entry.load()  # merge with what another process wrote meanwhile
        sources = sorted(set(current["sources"]) | set(_loaded_sources(entry.package)))
        keys = [item for item in current["passed"].get(kind, []) if item != key]
        current["passed"][kind] = [*keys, key][-MAX_KEYS:]
        entry.write(
            entry.path,
            {
                "schema": SCHEMA,
                "identity": entry.identity,
                "sources": sources,
                "sources_sha256": entry.running_digest(sources),
                "passed": current["passed"],
            },
        )
