"""What a Beads Dolt store inside a clone holds, told from the store's own files with the ``dolt``
command, and which Dolt servers run on a clone.  Nothing here starts a server, runs bd or uses the
network, and nothing signals a process."""

from __future__ import annotations

import json
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote, urlsplit

import yaml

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


# pid, command line, folder or None if unreadable, user or None if unreadable
Process = tuple[int, list[str], str | None, int | None]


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
        if argv and argv[-1] == "":
            argv = argv[:-1]  # the end of the last argument
        if not _is_server(argv):
            continue
        try:
            uid = entry.stat().st_uid
        except OSError:
            uid = None
        try:
            cwd = os.readlink(entry / "cwd")
        except FileNotFoundError:
            continue  # gone
        except OSError:
            cwd = None  # another user's
        found.append((int(entry.name), argv, cwd, uid))
    return found


def _output(command: list[str]) -> str:
    return subprocess.run(command, capture_output=True, text=True, timeout=30).stdout


def _lsof(*query: str) -> str:
    """What ``lsof``, wherever it is, answers to *query*; empty without it."""
    for tool in ("lsof", "/usr/sbin/lsof"):
        try:
            return _output([tool, *query])
        except FileNotFoundError:
            continue
        except (OSError, subprocess.SubprocessError):
            break
    return ""


#: a ``ps`` command line that runs ``dolt sql-server``; the path of dolt may hold spaces
_PS_SERVER = re.compile(r"(dolt|\.{0,2}/(?:.*?/)??dolt) ((?:-.*? )?sql-server(?: .*)?)")


def _ps_processes() -> list[Process]:
    """Where there is no ``/proc``: ``ps`` lists every user's servers, ``lsof`` gives the folders
    it may read.  A server ``lsof`` says nothing of has an unreadable folder.  An argument that
    holds a space comes apart here, and is then not understood."""
    listed = _output(["ps", "-axww", "-o", "pid=,uid=,command="])
    if not listed.strip():
        raise OSError("ps listed nothing")
    folders, pid = {}, 0
    for line in _lsof("-a", "-c", "dolt", "-d", "cwd", "-Fpn").splitlines():
        if line.startswith("p"):
            pid = int(line[1:])
        elif line.startswith("n"):
            folders[pid] = line[1:]
    found = []
    for line in listed.splitlines():
        number, _, rest = line.strip().partition(" ")
        uid, _, command = rest.strip().partition(" ")
        if match := _PS_SERVER.fullmatch(command.strip()):
            argv = [match[1], *match[2].split()]
            found.append((int(number), argv, folders.get(int(number)), int(uid)))
    return found


def _processes() -> list[Process] | None:
    """Every ``dolt sql-server`` on this host, or ``None`` when the processes cannot be listed."""
    proc = Path("/proc")
    try:
        if (proc / "self" / "cwd").exists():
            return _proc_processes(proc)
        return _ps_processes()
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def _open_files(pid: int) -> list[str] | None:
    """The paths *pid* holds open, links followed; ``None`` when they cannot be read."""
    if not Path("/proc/self/fd").exists():
        listed = _lsof("-p", str(pid), "-Fn").splitlines()
        return [line[1:] for line in listed if line.startswith("n/")]
    folder, found = Path(f"/proc/{pid}/fd"), []
    try:
        for entry in folder.iterdir():
            try:
                found.append(os.readlink(entry))
            except FileNotFoundError:
                continue  # closed since it was listed
    except FileNotFoundError:
        return []  # gone
    except OSError:
        return None
    return found


def _ended(pid: int) -> bool:
    """Whether *pid* is gone or a zombie; a process whose state cannot be read is not."""
    if not Path("/proc/self/stat").exists():
        return False
    try:
        stat = Path(f"/proc/{pid}/stat").read_bytes()
    except (FileNotFoundError, ProcessLookupError):
        return True
    except OSError:
        return False
    return stat[stat.rindex(b")") + 2 :][:1] in (b"Z", b"X")


def started(pid: int) -> str:
    """When *pid* started, to tell it from a later process given the same number; empty when that
    cannot be read."""
    if Path("/proc/self/stat").exists():
        try:
            stat = Path(f"/proc/{pid}/stat").read_bytes()
            # the command name may hold spaces and parentheses: fields start after the last ")"
            return stat[stat.rindex(b")") + 2 :].split()[19].decode()
        except (OSError, ValueError, IndexError):
            return ""
    try:
        return _output(["ps", "-o", "lstart=", "-p", str(pid)]).strip()
    except (OSError, subprocess.SubprocessError):
        return ""


# every option of ``dolt sql-server``, by what it takes
_DATA_OPTIONS = frozenset({"--data-dir", "--multi-db-dir"})
_VALUE_OPTIONS = _DATA_OPTIONS | frozenset(
    "--config --doltcfg-dir --host --port --user --password --timeout --loglevel --logformat "
    "--query-parallelism --max-connections --back-log --max-connections-timeout "
    "--privilege-file --branch-control-file --allow-cleartext-passwords --socket "
    "--remotesapi-port --golden --event-scheduler --mcp-port --mcp-user --mcp-password "
    "--mcp-database".split()
)
_FLAGS = frozenset(
    "--skip-root-user-initialization --readonly --no-auto-commit --remotesapi-readonly -r".split()
)
_SHORT_OPTIONS = frozenset({"-H", "-P", "-u", "-p", "-t", "-l", "-f"})


def _options(argv: list[str]) -> list[tuple[str, str]] | None:
    """The options of a server's command line with their values; ``None`` if any is unknown."""
    found, rest = [], iter(argv[1:])
    for arg in rest:
        name, equals, value = arg.partition("=")
        if arg == "sql-server" or arg in _FLAGS:
            continue
        if name in _VALUE_OPTIONS:
            if not equals and (value := next(rest, None)) is None:
                return None
            found.append((name, value))
        elif arg[:2] in _SHORT_OPTIONS:
            if len(arg) == 2 and next(rest, None) is None:
                return None
        else:
            return None
    return found


def _configured(path: Path) -> tuple[str, str] | None:
    """``data_dir`` and ``cfg_dir`` of a server's config file, empty where it names none; ``None``
    when the file cannot be read or understood."""
    try:
        if not path.is_file():
            return None
        document = yaml.safe_load(path.read_text()) or {}
    except (OSError, ValueError, yaml.YAMLError):
        return None
    if not isinstance(document, dict):
        return None
    values = tuple(document.get(key) or "" for key in ("data_dir", "cfg_dir"))
    if not all(isinstance(value, str) and "$" not in value for value in values):
        return None  # a variable is filled in from the server's own environment
    return values


def _folders(argv: list[str], cwd: str | None) -> tuple[list[Path], list[Path]] | None:
    """The data folders and the settings folders a server uses, links to databases included;
    ``None`` when its command line or config file cannot be understood."""
    if (options := _options(argv)) is None:
        return None
    data = [value for name, value in options if name in _DATA_OPTIONS]
    settings = [value for name, value in options if name == "--doltcfg-dir"]

    def place(value: str) -> Path | None:
        if value.startswith("/"):
            return Path(value)
        return Path(cwd, value) if cwd and value else None

    for name, value in options:
        if name != "--config":
            continue
        config_file = place(value)
        if config_file is None or (read := _configured(config_file)) is None:
            return None
        data += [read[0]] if read[0] else []
        settings += [read[1]] if read[1] else []
    served = [place(value) for value in data] if data else [Path(cwd) if cwd else None]
    kept = [place(value) for value in settings]
    if None in served or None in kept:
        return None
    try:
        links = [e for folder in served if folder.is_dir() for e in folder.iterdir()]
    except OSError:
        return None
    return served + [e for e in links if e.is_symlink()], kept


def _owner(folder: Path, clone: Path) -> str:
    """The clone or worktree nested in *clone* that *folder* belongs to; empty for *clone*'s."""
    top, here = Path(os.path.realpath(clone)), Path(os.path.realpath(folder))
    while here != top and here != here.parent:
        if (here / ".git").exists():
            return here.relative_to(top).as_posix()
        here = here.parent
    return ""


@dataclass(frozen=True)
class Servers:
    """The Dolt servers that bear on a clone."""

    #: run inside the clone and use nothing outside it: its own, and they end with it
    inside: tuple[int, ...] = ()
    #: use something inside the clone and are not its own
    pointed: tuple[int, ...] = ()
    #: why it could not be told whether there are more; empty when it was told
    unknown: str = ""
    #: which nested clone's or worktree's store a server of ``inside`` serves
    nested: tuple[tuple[int, str], ...] = ()

    def __bool__(self) -> bool:
        return bool(self.inside or self.pointed or self.unknown)


def servers(clone: Path, shared: Path) -> Servers:
    """The Dolt servers that bear on *clone*.  A server is the clone's own only if it runs inside
    it and every folder it uses is inside it and outside the shared server's folder *shared*.  One
    that runs there and serves data elsewhere is nobody's business here."""
    listed = _processes()
    # without a store a server could serve, what cannot be read elsewhere does not matter
    matters = (clone / STORES[0]).is_dir()
    if listed is None:
        return Servers(unknown="the processes cannot be listed" if matters else "")
    inside, pointed, unread, nested = [], [], [], []

    def own(folder: Path) -> bool:
        return _within(folder, clone) and not _within(folder, shared)

    for pid, argv, cwd, uid in listed:
        here = cwd is not None and own(Path(cwd))
        folders = _folders(argv, cwd)
        named = [v for a in argv[1:] if (v := a.rpartition("=")[2]).startswith("/")]
        # bd starts a clone's server as the user who runs it: another user's, unread, is not one
        if cwd is None and uid is not None and uid != os.getuid():
            if any(_within(path, clone) for path in [*named, *(sum(folders or (), []))]):
                pointed.append(pid)
            continue
        opened = _open_files(pid) if cwd is not None else []
        if cwd is not None and not opened and _ended(pid):
            continue  # it ended after it was listed
        # the database files it holds show what it serves, whatever its arguments say now
        held = [Path(f) for f in opened or [] if "/.dolt/noms/" in f]
        if folders is None or (opened is None and here):
            if not here and any(
                _within(path, clone) for path in [*named, *held, *([cwd] if cwd else [])]
            ):
                pointed.append(pid)
            elif here or matters:
                unread.append(pid)
            continue
        served, kept = folders
        if here and all(own(path) for path in served + kept + held):
            inside.append(pid)
            if label := next((n for f in served if (n := _owner(f, clone))), ""):
                nested.append((pid, label))
        elif any(_within(path, clone) for path in served + held + ([] if here else kept)):
            pointed.append(pid)
    unknown = ""
    if unread:
        unknown = f"what the Dolt server pid {', '.join(map(str, unread))} uses cannot be told"
    return Servers(tuple(sorted(inside)), tuple(sorted(pointed)), unknown, tuple(nested))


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
