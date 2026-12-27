"""What a Beads Dolt store inside a clone holds, told from the store's own files with the ``dolt``
command, and which Dolt servers run on a clone.  Nothing here starts a server, runs bd or uses the
network, and nothing signals a process."""

from __future__ import annotations

import json
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote, urlsplit

#: the store folders bd keeps inside a clone
STORES = (".beads/dolt/", ".beads/embeddeddolt/")
#: what bd and dolt put beside the databases of a store
_BESIDE_DATABASES = frozenset({".dolt", ".doltcfg", ".bd-dolt-ok", ".lock"})


def _rows(database: Path, query: str) -> list[dict]:
    result = subprocess.run(
        ["dolt", "sql", "-r", "json", "-q", query],
        cwd=database,
        capture_output=True,
        text=True,
        timeout=60,
        # inherited GIT_* dir variables would point away from the database
        env={
            **{key: value for key, value in os.environ.items() if not key.startswith("GIT_")},
            "DOLT_DISABLE_EVENT_FLUSH": "true",
        },
    )
    if result.returncode != 0:
        raise OSError("dolt could not read the database")
    return json.loads(result.stdout or "{}").get("rows", [])


def _text(value: str) -> str:
    return "'" + value.replace("\\", "\\\\").replace("'", "''") + "'"


def _count(database: Path, query: str) -> int:
    """The ``n`` of a count.  Through a running server dolt prints it as a string; one that is
    no number raises, so the store goes unproven."""
    return int(_rows(database, query)[0]["n"])


def outlives(url: str, clone: Path) -> bool:
    """Whether the remote at *url* is still there once *clone* is gone.  One on this host has to
    exist and lie outside the clone, links followed; a relative path cannot be told."""
    address = urlsplit(url.removeprefix("git+"))
    if address.scheme not in ("", "file"):
        return True
    if not address.scheme and ":" in address.path.split("/", 1)[0]:
        return True  # host:path
    host = "" if address.netloc == "localhost" else address.netloc
    path = Path(unquote(host + address.path))
    if not path.is_absolute() or not path.exists():
        return False
    return not path.resolve().is_relative_to(clone.resolve())


def _databases(store: Path) -> list[Path]:
    return [e for e in sorted(store.iterdir()) if e.name != ".dolt" and (e / ".dolt").is_dir()]


def has_remote(clone: Path) -> bool | None:
    """Whether a database in a store inside *clone* names a Dolt remote; ``None`` when that cannot
    be read.  It says nothing about what was pushed."""
    found, unread = 0, False
    for folder in STORES:
        try:
            if not (clone / folder).is_dir():
                continue
            for database in _databases(clone / folder):
                found += 1
                if _rows(database, "select name from dolt_remotes"):
                    return True
        except (OSError, ValueError, subprocess.SubprocessError):
            unread = True
    return None if unread or not found else False


def _within(path: str | Path, folder: Path) -> bool:
    return Path(os.path.realpath(path)).is_relative_to(os.path.realpath(folder))


Process = tuple[int, list[str], str | None]  # pid, command line, folder or None if unreadable


def _is_server(argv: list[str]) -> bool:
    return bool(argv) and Path(argv[0]).name == "dolt" and "sql-server" in argv


def _proc_processes(proc: Path) -> list[Process]:
    found = []
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            argv = (entry / "cmdline").read_bytes().decode(errors="replace").split("\0")
        except OSError:
            continue  # gone
        if not _is_server(argv):
            continue
        try:
            cwd = os.readlink(entry / "cwd")
        except FileNotFoundError:
            continue  # gone
        except OSError:
            cwd = None  # another user's
        found.append((int(entry.name), argv, cwd))
    return found


def _output(command: list[str]) -> str:
    return subprocess.run(command, capture_output=True, text=True, timeout=30).stdout


def _ps_processes() -> list[Process]:
    """Where there is no ``/proc``: ``ps`` lists every user's servers, ``lsof`` gives the folders
    it may read.  A server ``lsof`` says nothing of has an unreadable folder."""
    listed = _output(["ps", "-axww", "-o", "pid=,command="])
    if not listed.strip():
        raise OSError("ps listed nothing")
    folders, pid = {}, 0
    try:
        for line in _output(["lsof", "-a", "-c", "dolt", "-d", "cwd", "-Fpn"]).splitlines():
            if line.startswith("p"):
                pid = int(line[1:])
            elif line.startswith("n"):
                folders[pid] = line[1:]
    except (OSError, subprocess.SubprocessError):
        pass  # every folder is then unreadable
    rows = [line.split() for line in listed.splitlines()]
    return [(int(row[0]), row[1:], folders.get(int(row[0]))) for row in rows if _is_server(row[1:])]


def _processes() -> list[Process] | None:
    """Every ``dolt sql-server`` on this host, or ``None`` when the processes cannot be listed."""
    proc = Path("/proc")
    try:
        if (proc / "self" / "cwd").exists():
            return _proc_processes(proc)
        return _ps_processes()
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


@dataclass(frozen=True)
class Servers:
    """The Dolt servers that bear on a clone."""

    #: run inside the clone: its own, and they end with it
    inside: tuple[int, ...] = ()
    #: run elsewhere, or are the shared server, and name a path inside the clone
    pointed: tuple[int, ...] = ()
    #: why it could not be told whether there are more; empty when it was told
    unknown: str = ""

    def __bool__(self) -> bool:
        return bool(self.inside or self.pointed or self.unknown)


def servers(clone: Path, shared: Path) -> Servers:
    """The Dolt servers running on *clone*.  A server is the clone's by where it runs, so another
    clone's server, and the shared server in *shared*, are never counted as its own."""
    listed = _processes()
    # without a store a server could serve, what cannot be read does not matter
    matters = (clone / STORES[0]).is_dir()
    if listed is None:
        return Servers(unknown="the processes cannot be listed" if matters else "")
    inside, pointed, unread = [], [], []
    for pid, argv, cwd in listed:
        named = [value for arg in argv[1:] if (value := arg.rpartition("=")[2]).startswith("/")]
        if cwd is not None and _within(cwd, clone) and not _within(cwd, shared):
            inside.append(pid)
        elif any(_within(path, clone) for path in [*([cwd] if cwd else []), *named]):
            pointed.append(pid)
        elif cwd is None and not any(a.startswith(("--data-dir=/", "--data-dir /")) for a in argv):
            unread.append(pid)
    unknown = ""
    if unread and matters:
        unknown = f"where the Dolt server pid {', '.join(map(str, unread))} runs cannot be read"
    return Servers(tuple(sorted(inside)), tuple(sorted(pointed)), unknown)


def _database(database: Path, clone: Path) -> list[str]:
    name = database.name
    remotes, left_out = [], []
    for row in _rows(database, "select name, url from dolt_remotes"):
        if outlives(str(row["url"]), clone):
            remotes.append(row["name"])
        else:
            left_out.append(row["name"])  # never the address: it may hold a password
    pushed = [
        row
        for row in _rows(database, "select name, hash from dolt_remote_branches")
        if str(row["name"]).removeprefix("remotes/").split("/", 1)[0] in remotes
    ]

    def missing(commit: str) -> bool:
        if any(row["hash"] == commit for row in pushed):
            return False
        return not any(
            _count(
                database,
                f"select count(*) as n from dolt_log({_text(commit)}, '--not', "
                f"{_text(row['name'])})",
            )
            == 0
            for row in pushed
        )

    reasons = []
    for branch in _rows(database, "select name, hash from dolt_branches"):
        ref = f"{name}/{branch['name']}".replace("`", "``")
        if _count(database, f"select count(*) as n from `{ref}`.dolt_status"):
            reasons.append(
                f"Beads database {name}: branch {branch['name']} has uncommitted changes"
            )
        if missing(branch["hash"]):
            reasons.append(
                f"Beads database {name}: branch {branch['name']} has changes no remote has"
            )
    for tag in _rows(database, "select tag_name, tag_hash from dolt_tags"):
        if missing(tag["tag_hash"]):
            reasons.append(
                f"Beads database {name}: tag {tag['tag_name']} has changes no remote has"
            )
    if reasons:  # else "no remote has" reads as never pushed
        reasons += [
            f"Beads database {name}: remote {remote} was not counted: it is inside the clone "
            f"or not there now (see `dolt remote -v` in {database})"
            for remote in left_out
        ]
    if count := _count(database, "select count(*) as n from dolt_stashes"):
        reasons.append(f"Beads database {name}: {count} stash(es)")
    return reasons


def _empty_root(store: Path) -> bool:
    """Whether the database at the root of *store* is the one dolt makes for a server's folder:
    its first commit and nothing else."""
    return not _rows(store, "show tables") and all(
        _count(store, f"select count(*) as n from {table}") == expected
        for table, expected in (
            ("dolt_log", 1),
            ("dolt_branches", 1),
            ("dolt_status", 0),
            ("dolt_tags", 0),
            ("dolt_stashes", 0),
        )
    )


def unpushed(store: Path, clone: Path) -> list[str]:
    """Why deleting *store* could lose Beads data; empty only when every database in it is shown
    to be on a remote.  Tables Dolt ignores are never pushed by design and are not asked about."""
    where = store.relative_to(clone).as_posix()
    try:
        entries = sorted(store.iterdir())
        databases = _databases(store)
        extra = [e for e in entries if e not in databases and e.name not in _BESIDE_DATABASES]
        extra += [
            e
            for db in databases
            for e in sorted(db.iterdir())
            if e.name not in (".dolt", ".doltcfg")
        ]
        if extra:
            names = ", ".join(e.relative_to(clone).as_posix() for e in extra[:5])
            return [f"{where}: holds more than databases: {names}"]
        if not databases:
            return [f"{where}: no database that can be checked"]
        if (store / ".dolt" / "noms").is_dir() and not _empty_root(store):
            return [f"{where}: the folder is a database with content of its own"]
        return [reason for database in databases for reason in _database(database, clone)]
    except (OSError, ValueError, KeyError, IndexError, subprocess.SubprocessError) as exc:
        return [f"{where}: it could not be verified against a remote ({type(exc).__name__})"]
