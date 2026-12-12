"""Single-host coordination for a local audit log or task store."""
from __future__ import annotations

import threading
from contextlib import contextmanager
from pathlib import Path

try:
    import fcntl
except ImportError:  # pragma: no cover - process-local locking on Windows
    fcntl = None

_PROCESS_LOCK = threading.RLock()


@contextmanager
def locked_path(path: Path):
    # Use the same sidecar lock for every process sharing this file.
    with _PROCESS_LOCK, path.with_name(f".{path.name}.lock").open("a+b") as lock:
        if fcntl is not None:
            fcntl.flock(lock, fcntl.LOCK_EX)
        yield  # closing the handle releases the OS lock, even on an exception
