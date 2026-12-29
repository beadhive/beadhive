"""Writing to files the user owns without ever losing what they had.

:func:`write_text`/:func:`write_bytes`/:func:`copy` replace a file atomically, so a kill or a
full disk leaves the old bytes in place. Where a file cannot be replaced but could always be
saved, it is written in place. :func:`move_aside` is what bh does instead of deleting a user's
folder.
"""

from __future__ import annotations

import contextlib
import errno
import fcntl
import os
import re
import secrets
import stat
from datetime import datetime
from pathlib import Path

# A folder that takes no temporary file (or a mount that cannot keep its mode), and a name that
# cannot be renamed over (a single mounted file). Never ENOSPC or EDQUOT: those are reported.
_NOT_REPLACEABLE = frozenset(
    {errno.EACCES, errno.EPERM, errno.EROFS, errno.EBUSY, errno.EXDEV, errno.ENAMETOOLONG}
)

# A temporary of ours: ``.<name>.bh-<12 hex>.tmp``. The marker keeps a person's file out.
_TEMPORARY = re.compile(r"\A\..+\.bh-[0-9a-f]{12}\.tmp\Z", re.DOTALL)
# Longest part of a file's name used in its temporary's name, so that one fits wherever it does.
_STEM_BYTES = 200


def is_temporary(name: str) -> bool:
    """Whether ``name`` is the name of a temporary file these writers make."""
    return _TEMPORARY.match(name) is not None


def write_text(
    path: Path | str, text: str, *, new_mode: int | None = None, replaces: bool = False
) -> None:
    write_bytes(path, text.encode("utf-8"), new_mode=new_mode, replaces=replaces)


def write_bytes(
    path: Path | str, data: bytes, *, new_mode: int | None = None, replaces: bool = False
) -> None:
    """Replace ``path`` with ``data``: a temporary file beside it, fsync, ``os.replace``.

    A symlink is followed (its target is replaced, the link stays) and an existing file keeps
    its mode and group. A new file gets ``new_mode``, else what the umask gives.

    Whatever an in-place write could save stays saveable: a file that cannot be replaced, and a
    file with other hard links (a replace would leave those on the old content), is written in
    place. A file the user made read-only is refused, as an in-place write would have been.
    ``replaces=True`` is for a writer that has always replaced its file: it takes neither of
    those last two rules."""
    path = Path(path)
    try:
        before = path.stat()
    except FileNotFoundError:
        before = None
    if before is not None:
        if not stat.S_ISREG(before.st_mode):
            path.write_bytes(data)  # a device or pipe (/dev/stdout): never replace the node
            return
        if not replaces:
            if not os.access(path, os.W_OK):
                raise PermissionError(errno.EACCES, "Permission denied", str(path))
            if before.st_nlink > 1:
                _overwrite(path, data)
                return
    try:
        _replace(Path(os.path.realpath(path)), data, before, new_mode)
    except OSError as exc:
        if before is None or exc.errno not in _NOT_REPLACEABLE:
            raise
        _overwrite(path, data)


def _prefix(target: Path) -> str:
    return f".{os.fsdecode(os.fsencode(target.name)[:_STEM_BYTES])}.bh-"


def _sweep(target: Path) -> None:
    """Remove the temporaries a killed write of ``target`` left. A writer holds a lock on its
    temporary for as long as it lives, so one that can be locked belongs to nobody."""
    prefix = _prefix(target)
    left: list[str] = []
    with contextlib.suppress(OSError), os.scandir(target.parent) as entries:
        left = [
            entry.path
            for entry in entries
            if entry.name.startswith(prefix)
            and len(entry.name) == len(prefix) + len("0123456789ab.tmp")
            and is_temporary(entry.name)
            and entry.is_file(follow_symlinks=False)
        ]
    for path in left:
        with contextlib.suppress(OSError):
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                os.unlink(path)
            finally:
                os.close(fd)


def _new_temporary(path: Path, mode: int) -> int:
    """Create ``path`` with ``mode`` (less the umask) and lock it against :func:`_sweep`."""
    while True:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
        with contextlib.suppress(OSError):
            fcntl.flock(fd, fcntl.LOCK_EX)
        if os.fstat(fd).st_nlink:
            return fd
        os.close(fd)  # swept between the two calls


def _replace(target: Path, data: bytes, before: os.stat_result | None, new_mode: int | None):
    _sweep(target)
    temporary = target.with_name(f"{_prefix(target)}{secrets.token_hex(6)}.tmp")
    # Never wider than asked, even while being filled: private until an old file's mode is
    # applied, else ``new_mode``, else what the umask gives.
    mode = 0o600 if before else 0o666 if new_mode is None else new_mode
    fd = _new_temporary(temporary, mode)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            if before is not None:
                # one at a time: not being able to give the owner must not lose the group
                for uid, gid in ((before.st_uid, -1), (-1, before.st_gid)):
                    with contextlib.suppress(PermissionError):
                        os.fchown(stream.fileno(), uid, gid)
                os.fchmod(stream.fileno(), stat.S_IMODE(before.st_mode))
            elif new_mode is not None:
                os.fchmod(stream.fileno(), new_mode)
            os.fsync(stream.fileno())
            os.replace(temporary, target)  # still locked
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    with contextlib.suppress(OSError):
        directory = os.open(target.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)


def _write_at(fd: int, data: bytes, offset: int) -> None:
    view = memoryview(data)
    while view:
        written = os.pwrite(fd, view, offset)
        view, offset = view[written:], offset + written


def _overwrite(path: Path, data: bytes) -> None:
    """Write ``data`` into the file itself, taking the room for any growth first: a full disk
    then fails while every old byte is still there. A kill part way can still leave a mix."""
    fd = os.open(path, os.O_WRONLY)
    try:
        size = os.fstat(fd).st_size
        if len(data) > size:
            try:
                _write_at(fd, data[size:], size)
                os.fsync(fd)
            except BaseException:
                os.ftruncate(fd, size)
                raise
        _write_at(fd, data[:size], 0)
        os.ftruncate(fd, len(data))
        os.fsync(fd)
    finally:
        os.close(fd)


def copy(source: Path | str, destination: Path | str) -> None:
    """``shutil.copy`` onto a user's file: atomic, and an existing file keeps its own mode."""
    source = Path(source)
    write_bytes(destination, source.read_bytes(), new_mode=stat.S_IMODE(source.stat().st_mode))


def _now() -> datetime:
    return datetime.now().astimezone()


def move_aside(path: Path | str, *, into: Path | None = None) -> Path:
    """Rename ``path`` to a dated name nothing holds yet, beside it or in the folder ``into``,
    and return that name.

    Nothing is deleted or overwritten: the name is taken before the rename, so another run
    cannot choose it too. A failed rename raises with ``path`` as it was."""
    path = Path(path)
    stem = f"{path.name}.bak-{_now():%Y%m%d-%H%M%S}"
    folder = path.parent if into is None else into
    directory = path.is_dir() and not path.is_symlink()
    aside = folder / stem
    count = 1
    while True:
        try:
            if directory:  # a folder renames onto an empty one, a file onto a file
                os.mkdir(aside)
            else:
                os.close(os.open(aside, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
            break
        except FileExistsError:
            count += 1
            aside = folder / f"{stem}-{count}"
    try:
        os.rename(path, aside)
    except OSError:
        with contextlib.suppress(OSError):
            os.rmdir(aside) if directory else os.unlink(aside)
        raise
    return aside
