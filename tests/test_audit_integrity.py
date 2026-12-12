"""Audit log correctness across restarts, processes and concurrent HTTP workers."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import traceback
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from taiyi.core.audit import AuditIntegrityError, AuditLog


def test_in_memory_http_workers_share_one_chain():
    log = AuditLog()
    with ThreadPoolExecutor(max_workers=8) as pool:
        records = list(pool.map(lambda n: log.append("action", n=n), range(200)))
    assert sorted(record.seq for record in records) == list(range(200))
    assert log.verify() == (True, None)


def test_parallel_writers_share_one_chain(tmp_path):
    path = tmp_path / "audit.jsonl"
    logs = [AuditLog(path), AuditLog(path)]
    with ThreadPoolExecutor(max_workers=8) as pool:
        records = list(pool.map(lambda n: logs[n % 2].append("action", n=n), range(80)))
    assert sorted(record.seq for record in records) == list(range(80))
    for log in [*logs, AuditLog(path)]:
        assert log.verify() == (True, None)
        assert sorted(record.payload["n"] for record in log.records) == list(range(80))
    if os.name == "posix":
        assert path.stat().st_mode & 0o077 == 0


@pytest.mark.skipif(os.name != "posix", reason="cross-process locks on macOS and Linux")
def test_independent_processes_serialize_appends(tmp_path):
    path = tmp_path / "audit.jsonl"
    src = Path(__file__).resolve().parents[1] / "src"
    code = """
from taiyi.core.audit import AuditLog
import sys
log = AuditLog(sys.argv[1])
for i in range(30):
    log.append("action", worker=sys.argv[2], i=i)
"""
    workers = [
        subprocess.Popen(
            [sys.executable, "-c", code, str(path), str(n)],
            env={**os.environ, "PYTHONPATH": str(src)},
        )
        for n in range(3)
    ]
    try:
        for worker in workers:
            assert worker.wait(timeout=30) == 0
    finally:
        for worker in workers:
            if worker.poll() is None:
                worker.kill()
                worker.wait()
    log = AuditLog(path)
    assert len(log) == 90
    assert log.verify() == (True, None)


@pytest.mark.parametrize("bad", [b'{"sensitive-data":', b'{"sensitive-data":123}', b'\xff'])
def test_malformed_tail_is_rejected_without_leaking_data(tmp_path, bad):
    path = tmp_path / "audit.jsonl"
    log = AuditLog(path)
    log.append("start")
    original = path.read_bytes() + bad
    path.write_bytes(original)
    with pytest.raises(AuditIntegrityError, match="sequence 1") as caught:
        AuditLog(path)
    assert "sensitive-data" not in "".join(traceback.format_exception(caught.value))
    assert log.verify() == (False, 1)
    with pytest.raises(AuditIntegrityError):
        log.append("should-not-append")
    assert path.read_bytes() == original
    assert len(log) == 1


def test_changed_payload_or_missing_tail_is_detected(tmp_path):
    path = tmp_path / "audit.jsonl"
    log = AuditLog(path)
    log.append("start", value="before")
    log.append("end")
    original = path.read_bytes()
    path.write_bytes(original.replace(b"before", b"edited"))
    assert log.verify() == (False, 0)
    with pytest.raises(AuditIntegrityError, match="sequence 0"):
        AuditLog(path)

    path.write_bytes(original.splitlines(keepends=True)[0])
    with pytest.raises(AuditIntegrityError, match="sequence 1"):
        log.append("should-not-append")
    path.unlink()
    with pytest.raises(AuditIntegrityError):
        log.append("should-not-recreate")
    assert not path.exists()


def test_payload_is_a_snapshot_and_legacy_final_newline_is_optional(tmp_path):
    path = tmp_path / "audit.jsonl"
    log = AuditLog(path)
    data = {"items": ["第一行\u2028第二行"]}
    log.append("start", data=data)
    data["items"].clear()
    assert log.verify() == (True, None)
    path.write_bytes(path.read_bytes().rstrip(b"\n"))
    reloaded = AuditLog(path)
    reloaded.append("second")
    reloaded.append("third")
    assert [json.loads(line)["seq"] for line in path.read_bytes().splitlines()] == [0, 1, 2]
    assert AuditLog(path).verify() == (True, None)


def test_failed_sync_does_not_publish_an_in_memory_success(tmp_path, monkeypatch):
    log = AuditLog(tmp_path / "audit.jsonl")
    log.append("start")

    def failed_sync(fd):
        raise OSError("fsync failed")

    monkeypatch.setattr(os, "fsync", failed_sync)
    with pytest.raises(OSError, match="fsync failed"):
        log.append("end")
    assert len(log) == 1
