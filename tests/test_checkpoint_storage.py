"""Private run files, atomic publication, and per-task recovery failures."""
from __future__ import annotations

import errno
import json
import os
import stat

import pytest

from taiyi.runtime.context import TaskContext
from taiyi.runtime.persistence import RunStore, checkpoint_digest, restore_context
from taiyi.runtime.protocol import CheckpointIncompatibleError, RunPhase


def _record(store, task_id="task-1"):
    ctx = TaskContext(task_id=task_id, prompt="private prompt", scenario="default")
    ctx.recovery_profile = "original"
    store.record(ctx, RunPhase.READY, "started")
    return ctx


def test_private_run_files_and_profile_round_trip(tmp_path):
    base = tmp_path / "state"
    store = RunStore(base)
    assert list(store.iter_checkpoints()) == []
    assert not base.exists()
    _record(store)
    task = base / "runs" / "task-1"
    for path in (base, task.parent, task):
        assert stat.S_IMODE(path.stat().st_mode) == 0o700
    for path in (task / "events.jsonl", task / "checkpoint.json"):
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    snapshot = store.load("task-1")["context"]
    assert restore_context(snapshot).recovery_profile == "original"
    del snapshot["recovery_profile"]
    assert restore_context(snapshot).recovery_profile == ""


@pytest.mark.parametrize("task_id", ["", ".", "..", "../x", "a/b", "a\\b", "a b", "a\x00b", "a" * 256, 5])
def test_unsafe_ids_never_alias_existing_tasks(tmp_path, task_id):
    store = RunStore(tmp_path)
    _record(store, "a_b")
    before = store.load("a_b")
    with pytest.raises(ValueError, match="unsafe task id"):
        _record(store, task_id)
    with pytest.raises(ValueError, match="unsafe task id"):
        store.load(task_id)
    assert store.load("a_b") == before


@pytest.mark.parametrize("case", ["array", "invalid_utf8", "truncated", "mismatch", "continuation", "digest"])
def test_malformed_checkpoint_cannot_disrupt_healthy_siblings(tmp_path, case):
    store = RunStore(tmp_path)
    _record(store, "bad")
    _record(store, "healthy")
    file = tmp_path / "runs/bad/checkpoint.json"
    if case in {"array", "invalid_utf8", "truncated"}:
        file.write_bytes({"array": b"[]", "invalid_utf8": b"\xff", "truncated": b'{"private prompt"'}[case])
    else:
        doc = store.load("bad")
        if case == "mismatch":
            doc["context"]["task_id"] = "healthy"
        elif case == "continuation":
            doc["continuation"] = ["private prompt"]
        if case == "digest":
            doc["digest"] = "tampered"
        else:
            doc["digest"] = checkpoint_digest(doc["context"], doc["continuation"])
        file.write_text(json.dumps(doc), encoding="utf-8")

    with pytest.raises(CheckpointIncompatibleError):
        store.load("bad")
    recovered = {item["context"]["task_id"]: item for item in store.iter_checkpoints()}
    assert recovered["healthy"] == store.load("healthy")
    assert recovered["bad"]["_load_error"]
    assert "private prompt" not in recovered["bad"]["_load_error"]


@pytest.mark.parametrize("part", ["runs", "task-1", "events.jsonl", "checkpoint.json"])
def test_no_run_data_follows_symlinks(tmp_path, part):
    store = RunStore(tmp_path)
    task = tmp_path / "runs" / "task-1"
    target = tmp_path / "outside"
    if part in {"runs", "task-1"}:
        target.mkdir()
        link = task.parent if part == "runs" else task
    else:
        target.write_bytes(b"untouched")
        link = task / part
    link.parent.mkdir(exist_ok=True, parents=True)
    link.symlink_to(target)
    with pytest.raises((OSError, CheckpointIncompatibleError)):
        _record(store)
    if part != "events.jsonl":
        assert next(iter(store.iter_checkpoints()))["_load_error"]
    assert link.is_symlink()
    if target.is_dir():
        assert not list(target.iterdir())
    else:
        assert target.read_bytes() == b"untouched"


def test_failed_replace_preserves_previous_snapshot_and_cleans_private_temp(tmp_path, monkeypatch):
    store = RunStore(tmp_path)
    ctx = _record(store)
    directory = tmp_path / "runs" / ctx.task_id
    before = store.load(ctx.task_id)

    def refuse(src, dst, *, src_dir_fd, dst_dir_fd):
        assert src_dir_fd == dst_dir_fd
        assert stat.S_IMODE(os.stat(src, dir_fd=src_dir_fd).st_mode) == 0o600
        raise OSError("publication failed")

    monkeypatch.setattr(os, "replace", refuse)
    with pytest.raises(OSError, match="publication failed"):
        store.record(ctx, RunPhase.PARSING, "start_parsing")
    assert store.load(ctx.task_id) == before
    assert {x.name for x in directory.iterdir()} == {"events.jsonl", "checkpoint.json"}


@pytest.mark.parametrize("error", [errno.EINVAL, errno.ENOTSUP, errno.EIO])
def test_unsupported_directory_sync_does_not_disable_file_sync(tmp_path, monkeypatch, error):
    store = RunStore(tmp_path)
    fsync = os.fsync
    synced = []

    def simulate(fd):
        if stat.S_ISDIR(os.fstat(fd).st_mode):
            raise OSError(error, "directory fsync")
        fsync(fd)
        synced.append(fd)

    monkeypatch.setattr(os, "fsync", simulate)
    if error == errno.EIO:
        with pytest.raises(OSError, match="directory fsync"):
            _record(store)
    else:
        _record(store)
        assert len(synced) == 2  # event stream and checkpoint
        assert store.load("task-1")["context"]["task_id"] == "task-1"


def test_atomic_publication_during_open_reads_current_checkpoint(tmp_path, monkeypatch):
    store = RunStore(tmp_path)
    ctx = _record(store)
    opened = os.open
    replaced = False

    def publish_after_open(path, flags, *args, **kwargs):
        nonlocal replaced
        fd = opened(path, flags, *args, **kwargs)
        if path == "checkpoint.json" and not replaced:
            replaced = True
            store.record(ctx, RunPhase.PARSING, "start_parsing")
            assert os.fstat(fd).st_nlink == 0
        return fd

    monkeypatch.setattr(os, "open", publish_after_open)
    data = store.load(ctx.task_id)
    assert replaced and data["context"]["phase"] == RunPhase.PARSING.value
