"""Whether a Beads Dolt store inside a clone holds anything no remote has, told from the store's
own files with the ``dolt`` command: no server, no bd, no network."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from . import safety

#: the store folders bd keeps inside a clone
STORES = (".beads/dolt/", ".beads/embeddeddolt/")
#: what bd and dolt put beside the databases of a store
_BESIDE_DATABASES = frozenset({".dolt", ".doltcfg", ".bd-dolt-ok"})


def _rows(database: Path, query: str) -> list[dict]:
    result = subprocess.run(
        ["dolt", "sql", "-r", "json", "-q", query],
        cwd=database,
        capture_output=True,
        text=True,
        timeout=60,
        env={**safety._clean_env(), "DOLT_DISABLE_EVENT_FLUSH": "true"},
    )
    if result.returncode != 0:
        raise OSError("dolt could not read the database")
    return json.loads(result.stdout or "{}").get("rows", [])


def _text(value: str) -> str:
    return "'" + value.replace("\\", "\\\\").replace("'", "''") + "'"


def _database(database: Path, clone: Path) -> list[str]:
    name = database.name
    inside = f"file://{clone.resolve()}/"
    # a remote inside the clone goes with it
    remotes = [
        row["name"]
        for row in _rows(database, "select name, url from dolt_remotes")
        if not str(row["url"]).startswith(inside)
    ]
    pushed = [
        row
        for row in _rows(database, "select name, hash from dolt_remote_branches")
        if str(row["name"]).removeprefix("remotes/").split("/", 1)[0] in remotes
    ]

    def missing(commit: str) -> bool:
        if any(row["hash"] == commit for row in pushed):
            return False
        return not any(
            _rows(
                database,
                f"select count(*) as n from dolt_log({_text(commit)}, '--not', "
                f"{_text(row['name'])})",
            )[0]["n"]
            == 0
            for row in pushed
        )

    reasons = []
    for branch in _rows(database, "select name, hash from dolt_branches"):
        ref = f"{name}/{branch['name']}".replace("`", "``")
        if _rows(database, f"select count(*) as n from `{ref}`.dolt_status")[0]["n"]:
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
    if count := _rows(database, "select count(*) as n from dolt_stashes")[0]["n"]:
        reasons.append(f"Beads database {name}: {count} stash(es)")
    return reasons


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
        return [reason for database in databases for reason in _database(database, clone)]
    except (OSError, ValueError, KeyError, IndexError, subprocess.SubprocessError) as exc:
        return [f"{where}: it could not be verified against a remote ({type(exc).__name__})"]
