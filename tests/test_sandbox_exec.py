"""sandbox_exec backend — real OS-level isolation on macOS.

An explicitly requested isolation backend must be present. The OS-level tests
also exercise actual commands on supported macOS hosts.
"""
from __future__ import annotations

import platform
import shutil
import socket

import pytest

from taiyi.scheduler.planner import PlanStep
from taiyi.tools import SandboxExecutor

_ON_MACOS = platform.system() == "Darwin" and shutil.which("sandbox-exec") is not None


def _exec(sandbox, backend, command, args=None):
    ex = SandboxExecutor(sandbox, backend=backend)
    return ex.execute(PlanStep(tool=f"shell:{command}", args=list(args or [])))


def test_missing_isolation_never_degrades_to_local(tmp_path, monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda name: None)
    with pytest.raises(ValueError, match="isolation"):
        SandboxExecutor(tmp_path, backend="sandbox_exec")


@pytest.mark.skipif(not _ON_MACOS, reason="sandbox-exec is macOS-only")
def test_sandbox_exec_allows_writing_inside_sandbox(tmp_path):
    res = _exec(tmp_path, "sandbox_exec", "sh", ["-c", "echo hello > inside.txt; cat inside.txt"])
    assert res.ok, res.output
    assert "hello" in res.output
    assert (tmp_path / "inside.txt").exists()


@pytest.mark.skipif(not _ON_MACOS, reason="sandbox-exec is macOS-only")
def test_sandbox_exec_blocks_write_outside_sandbox(tmp_path):
    # Try to write to a path OUTSIDE the sandbox dir. The kernel must refuse it.
    outside = tmp_path.parent / "escape_target.txt"
    if outside.exists():
        outside.unlink()
    res = _exec(tmp_path, "sandbox_exec", "sh",
                ["-c", 'echo outside > "$1"', "sh", str(outside)])
    # The write should fail (sandbox violation) — the file must NOT be created.
    assert not outside.exists(), "sandbox failed: wrote outside the sandbox dir"
    # And the command reports failure (non-zero exit / sandbox error in stderr).
    assert not res.ok


@pytest.mark.skipif(not _ON_MACOS, reason="sandbox-exec is macOS-only")
def test_sandbox_exec_blocks_network(tmp_path):
    # A live local listener distinguishes network denial from a closed port.
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        port = str(listener.getsockname()[1])
        res = _exec(tmp_path, "sandbox_exec", "/usr/bin/nc", ["-z", "-w", "1", "127.0.0.1", port])
        assert not res.ok
        listener.settimeout(0.2)
        with pytest.raises(TimeoutError):
            listener.accept()


@pytest.mark.skipif(not _ON_MACOS, reason="sandbox-exec is macOS-only")
def test_sandbox_exec_normal_commands_work(tmp_path):
    # Sanity: a normal self-contained command (no host-config dependency) runs
    # fine inside the sandbox. We avoid git here — its macOS xcrun shim reaches
    # into host paths that isolation rightly blocks; a sandboxed agent that needs
    # git should run it with HOME pointed at the sandbox and dev tools detached.
    res = _exec(tmp_path, "sandbox_exec", "sh", [
        "-c", "echo hello > out.txt && cat out.txt && ls -1",
    ])
    assert res.ok, res.output
    assert "hello" in res.output
    assert "out.txt" in res.output
    assert (tmp_path / "out.txt").exists()


@pytest.mark.skipif(not _ON_MACOS, reason="sandbox-exec is macOS-only")
def test_sandbox_exec_subprocess_fork_allowed(tmp_path):
    # Pipes and subshells require fork; the profile must allow it.
    res = _exec(tmp_path, "sandbox_exec", "sh", ["-c", "echo a | cat; (echo b)"])
    assert res.ok, res.output
    assert "a" in res.output and "b" in res.output
