"""Append-only audit chain for the local gateway and CLI.

Each event commits to its predecessor. Verification detects broken links and
changed records. Detecting a rewritten chain or removal of a valid suffix after
a restart requires anchoring the head outside the file.
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import BinaryIO

try:
    import fcntl
except ImportError:  # pragma: no cover - process-local locking on Windows
    fcntl = None

GENESIS = "0" * 64
_PROCESS_LOCK = threading.RLock()


class AuditIntegrityError(ValueError):
    """Never include the raw record, prompt or exception text in a diagnostic."""

    def __init__(self, seq: int):
        self.seq = seq
        super().__init__(
            f"Audit log integrity check failed at sequence {seq}. "
            "Preserve the log and restore a verified backup before continuing."
        )


@contextmanager
def _locked_path(path: Path):
    # Use the same sidecar lock for every process sharing this log.
    with _PROCESS_LOCK, path.with_name(f".{path.name}.lock").open("a+b") as lock:
        if fcntl is not None:
            fcntl.flock(lock, fcntl.LOCK_EX)
        yield  # closing the handle releases the OS lock, even on an exception


@dataclass
class AuditRecord:
    seq: int
    ts: float
    event: str
    payload: dict
    prev_hash: str
    hash: str = ""

    def _digest(self) -> str:
        body = {
            "seq": self.seq,
            "ts": self.ts,
            "event": self.event,
            "payload": self.payload,
            "prev_hash": self.prev_hash,
        }
        canonical = json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def sealed(self) -> "AuditRecord":
        self.hash = self._digest()
        return self

    def valid_at(self, seq: int, previous: str) -> bool:
        return (
            type(self.seq) is int and self.seq == seq
            and self.prev_hash == previous and self.hash == self._digest()
        )


class AuditLog:
    """JSONL persistence is optional. Each append refreshes other writers' events.

    Supported shared files are local macOS/Linux files with advisory locking.
    In memory, records remain a snapshot until the next append or verify.
    """

    def __init__(self, path: str | Path | None = None):
        self.path = Path(path) if path else None
        self.records: list[AuditRecord] = []
        self._lock = threading.RLock()
        self._tail = 0
        if self.path and self.path.exists():
            with _locked_path(self.path), self.path.open("rb") as handle:
                self._sync(handle)

    def _sync(self, handle: BinaryIO, *, full: bool = False) -> bool:
        """Check the last known record and consume new lines under the file lock.

        Rechecking the anchor detects truncation without rescanning the entire
        history on every write. Startup and explicit verification check all lines.
        Return whether a final newline is needed before appending.
        """
        seq = 0 if full else max(0, len(self.records) - 1)
        previous = self.records[seq - 1].hash if seq else GENESIS
        handle.seek(0 if full else self._tail)
        tail = self._tail
        pending = []
        needs_newline = False
        while True:
            start = handle.tell()
            line = handle.readline()
            if not line:
                break
            needs_newline = not line.endswith(b"\n")
            if not line.strip():
                continue
            try:
                rec = AuditRecord(**json.loads(line.decode("utf-8")))
                valid = rec.valid_at(seq, previous)
            except (TypeError, ValueError, RecursionError):
                raise AuditIntegrityError(seq) from None
            if not valid or (seq < len(self.records) and rec.hash != self.records[seq].hash):
                raise AuditIntegrityError(seq)
            if seq >= len(self.records):
                pending.append(rec)
            tail = start
            previous = rec.hash
            seq += 1
        if seq < len(self.records):
            raise AuditIntegrityError(seq)
        self.records.extend(pending)
        self._tail = tail
        return needs_newline

    @property
    def head_hash(self) -> str:
        with self._lock:
            return self.records[-1].hash if self.records else GENESIS

    @contextmanager
    def _writer(self):
        if self.path is None:
            yield None
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with _locked_path(self.path):
            if self.records and not self.path.exists():
                raise AuditIntegrityError(0)
            fd = os.open(self.path, os.O_CREAT | os.O_APPEND | os.O_RDWR, 0o600)
            with os.fdopen(fd, "a+b") as handle:
                if self._sync(handle):
                    handle.write(b"\n")
                yield handle

    def append(self, event: str, **payload) -> AuditRecord:
        timestamp = payload.pop("ts", None) or time.time()
        # Detach nested mutable inputs and normalize keys as they appear on disk.
        snapshot = json.loads(json.dumps(payload, ensure_ascii=False))
        with self._lock:
            with self._writer() as handle:
                rec = AuditRecord(
                    len(self.records), timestamp, event, snapshot, self.head_hash
                ).sealed()
                start = handle.tell() if handle is not None else 0
                if handle is not None:
                    line = json.dumps(asdict(rec), ensure_ascii=False, separators=(",", ":"))
                    handle.write(line.encode("utf-8") + b"\n")
                    handle.flush()
                    os.fsync(handle.fileno())
            # The new record is visible in memory only after a successful write.
            self._tail = start
            self.records.append(rec)
            return rec

    def verify(self) -> tuple[bool, int | None]:
        """Verify memory and persistent records, returning the first broken sequence."""
        with self._lock:
            previous = GENESIS
            for seq, rec in enumerate(self.records):
                if not rec.valid_at(seq, previous):
                    return False, seq
                previous = rec.hash
            if self.path is not None:
                if not self.path.exists():
                    return (False, 0) if self.records else (True, None)
                with _locked_path(self.path), self.path.open("rb") as handle:
                    try:
                        self._sync(handle, full=True)
                    except AuditIntegrityError as exc:
                        return False, exc.seq
            return True, None

    def __len__(self) -> int:
        with self._lock:
            return len(self.records)
