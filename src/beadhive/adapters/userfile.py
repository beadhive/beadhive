"""Writing to files the user owns without ever losing what they had.

:func:`write_text`/:func:`write_bytes`/:func:`copy` replace a file atomically, so a kill or a
full disk leaves the old bytes in place. :func:`move_aside` is what bh does instead of
deleting a user's folder.
"""

from __future__ import annotations

import contextlib
import os
import secrets
import stat
from datetime import datetime
from pathlib import Path


def write_text(path: Path | str, text: str, *, new_mode: int | None = None) -> None:
    write_bytes(path, text.encode("utf-8"), new_mode=new_mode)


def write_bytes(path: Path | str, data: bytes, *, new_mode: int | None = None) -> None:
    """Replace ``path`` with ``data``: a temporary file beside it, fsync, ``os.replace``.

    A symlink is followed (its target is replaced, the link stays) and an existing file keeps
    its mode and group. A new file gets ``new_mode``, else what the umask gives. A file the
    user made read-only is refused, as an in-place write would have been."""
    path = Path(path)
    try:
        before = path.stat()
    except FileNotFoundError:
        before = None
    if before is not None:
        if not stat.S_ISREG(before.st_mode):
            path.write_bytes(data)  # a device or pipe (/dev/stdout): never replace the node
            return
        if not os.access(path, os.W_OK):
            raise PermissionError(13, "Permission denied", str(path))
    target = Path(os.path.realpath(path))
    temporary = target.with_name(f".{target.name}.{secrets.token_hex(6)}.tmp")
    # Private until the old file's mode is applied; 0o666 lets the umask decide a new file's.
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600 if before else 0o666)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            if before is not None:
                with contextlib.suppress(PermissionError):
                    os.fchown(stream.fileno(), before.st_uid, before.st_gid)
                os.fchmod(stream.fileno(), stat.S_IMODE(before.st_mode))
            elif new_mode is not None:
                os.fchmod(stream.fileno(), new_mode)
            os.fsync(stream.fileno())
        os.replace(temporary, target)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    with contextlib.suppress(OSError):
        directory = os.open(target.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)


def copy(source: Path | str, destination: Path | str) -> None:
    """``shutil.copy`` onto a user's file: atomic, and an existing file keeps its own mode."""
    source = Path(source)
    write_bytes(destination, source.read_bytes(), new_mode=stat.S_IMODE(source.stat().st_mode))


def _now() -> datetime:
    return datetime.now().astimezone()


def move_aside(path: Path | str) -> Path:
    """Rename ``path`` to a dated name beside it that nothing holds yet, and return that name.

    Nothing is deleted or overwritten. A failed rename raises with ``path`` as it was."""
    path = Path(path)
    stem = f"{path.name}.bak-{_now():%Y%m%d-%H%M%S}"
    aside = path.with_name(stem)
    count = 1
    while os.path.lexists(aside):
        count += 1
        aside = path.with_name(f"{stem}-{count}")
    os.rename(path, aside)
    return aside
