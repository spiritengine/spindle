"""Coordinate archive-inclusive readers with the live-to-archive move."""

import fcntl
import os
import time
from contextlib import contextmanager
from pathlib import Path

SPOOL_ARCHIVE_DIRNAME = "archive"
_READ_WAIT_SECONDS = 5.0


class ArchiveReadBusy(RuntimeError):
    """The reader could not establish a stable location before its deadline."""


@contextmanager
def archive_location_guard(store: Path, *, moving: bool = False):
    """While a reader holds this directory inode, a restored spool stays live.

    Only the best-effort archiver takes the exclusive lock. It never waits for
    a reader. Restores may proceed: they publish live before withdrawing the
    archive. Readers can therefore scan archive then live exactly once. Opening
    the directory read-only also works for old stores and creates no artifact.
    """
    try:
        fd = os.open(store, os.O_RDONLY | os.O_DIRECTORY)
    except (FileNotFoundError, NotADirectoryError):
        yield False
        return
    try:
        mode = fcntl.LOCK_EX if moving else fcntl.LOCK_SH
        deadline = None
        while True:
            try:
                fcntl.flock(fd, mode | fcntl.LOCK_NB)
            except BlockingIOError:
                if moving:
                    yield False
                    return
                now = time.monotonic()
                if deadline is None:
                    deadline = now + _READ_WAIT_SECONDS
                remaining = deadline - now
                if remaining <= 0:
                    raise ArchiveReadBusy("archive location is busy; retry the history read") from None
                time.sleep(min(remaining, 0.01))
            else:
                break
        yield True
    finally:
        os.close(fd)
