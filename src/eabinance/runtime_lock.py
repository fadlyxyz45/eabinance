"""Process-level lock for the automatic Demo scanner."""

from __future__ import annotations

import fcntl
from pathlib import Path
from typing import TextIO


def acquire_single_instance_lock(path: str | Path = ".runtime/eabinance-scan.lock") -> TextIO:
    """Acquire a non-blocking process lock and return its live file handle."""
    lock_path = Path(path)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    handle = lock_path.open("a+", encoding="utf-8")
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        raise RuntimeError(
            "Another automatic eabinance scanner instance already holds the execution lock."
        ) from None
    return handle
