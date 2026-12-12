"""Publish a staged directory while retaining the previous version."""

import fcntl
import os
import stat
from pathlib import Path
from uuid import uuid4


def publish_staged_directory(staged: Path, target: Path) -> Path | None:
    """Switch a sibling directory into place, restoring the old one on failure.

    Successful replacements retain the prior directory as a recovery copy.
    Cooperating publishers serialize through a private per-target lock.
    """
    if staged.parent != target.parent or staged.is_symlink() or not staged.is_dir():
        raise ValueError("staged output must be a non-symlink sibling directory")
    lock = target.with_name(f".{target.name}.publish.lock")
    fd = os.open(lock, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_nlink != 1:
            raise ValueError("publication lock must be a private owned file")
        if info.st_mode & 0o077:
            raise ValueError("publication lock must not be group or world accessible")
        fcntl.flock(fd, fcntl.LOCK_EX)
        if target.is_symlink() or (target.exists() and not target.is_dir()):
            raise ValueError("existing output must be a non-symlink directory")
        previous = None
        if target.exists():
            previous = target.with_name(f".{target.name}.previous-{uuid4().hex}")
            if previous.exists() or previous.is_symlink():
                raise FileExistsError("previous-output destination already exists")
            target.rename(previous)
        try:
            staged.rename(target)
        except Exception:
            if previous is not None and not target.exists() and not target.is_symlink():
                previous.rename(target)
            raise
        return previous
    finally:
        os.close(fd)
