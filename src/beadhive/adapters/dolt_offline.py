"""Whether a Beads Dolt store inside a clone holds anything no remote has, told from the store's
own files with the ``dolt`` command: no server, no bd, no network."""

from __future__ import annotations

import json
import os
import subprocess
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
        databases = [e for e in entries if e.name != ".dolt" and (e / ".dolt").is_dir()]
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
